"""Prepare current-plan work for rolling and APS joint scheduling."""
from datetime import datetime, timedelta
import json
from math import ceil

from sqlalchemy import text

from app.services.customer_grade import current_customer_grade
from app.services.dispatch_boundary import dispatch_revision
from app.services.duration import duration_for_quantity
from app.services.execution_completion import remaining_to_schedule
from app.services.ids import new_id
from .constraint_model import ConstraintService, as_constraints
from .occupancy import fixed_task_facts, occupies_plan_capacity
from .outsource_capacity import assess_outsource
from .outsource_inputs import (
    RECEIVED, committed_parts, device_bindings, device_changeovers, device_times,
    load_order_policies, process_policy, route_snapshot,
)
from .rolling_progress import inherited_details, reported_prefix, split_tag
from .work_details import schedule_details


def rolling_remaining(row):
    if '_rolling_plan_quantity' in row:
        return float(row['_rolling_plan_quantity'])
    return remaining_to_schedule(row['n_plan_quantity'], row.get('actual_quantity'), row.get('report_event_count'),
                                 row['c_task_status'] in ('completed', 'cancelled'))


def rolling_quantity_conflicts(rows):
    return [{'orderId':r['c_order_id'],'orderNo':r['c_order_no'],'taskId':r['c_task_id'],
             'processName':r['c_process_name'],'code':'OPERATION_QUANTITY_UNRESOLVED','message':r['_plan_quantity_issue']}
            for r in rows if r.get('_plan_quantity_issue')]


def rolling_capability_conflicts(db, rows, resources, started):
    """Check prepared factory/vendor options before building a schedule."""
    capacity = ConstraintService(db, started, 1440)
    max_lead = ((datetime.max.date() - started.date()).days - 2) * 1440
    conflicts = {}
    for row in rows:
        constraints = row['_constraints']
        rule = as_constraints(constraints.get('outsourceRule'))
        operation = {'constraints': constraints, 'process_code': row['c_process_code'],
                     'process_name': row['c_process_name'], 'process_id': row['c_order_process_id'],
                     'specification': row.get('c_specification')}
        external, external_error = assess_outsource(rule, operation, row['_remaining'], max_lead)
        if external and rule.get('mode') == '必须委外':
            continue
        candidates = capacity.production_candidates(operation, row.get('c_product_id'), resources)
        if external_error and rule.get('mode') != '可委外':
            code, message = external_error
        elif not candidates:
            code, message = 'RESOURCE_CAPABILITY_MISMATCH', '没有符合当前工序、规格和设备规则的可用机台'
        elif constraints.get('inhouseUnavailable'):
            code, message = 'ROUTE_DURATION_MISSING', '该工序缺少可用的标准工时或设备节拍'
        else:
            continue
        if external_error and rule.get('mode') == '可委外':
            message += f'，委外也不可用（{external_error[1]}）'
        elif external:
            message += '，如需委外请先确认委外任务'
        task_id = row['_source_task_id']
        conflicts[task_id, code, message] = {
            'orderId': row['c_order_id'], 'orderNo': row['c_order_no'],
            'orderLineNo': row.get('c_order_line_no'), 'productId': row.get('c_product_id'),
            'taskId': task_id, 'processCode': row['c_process_code'], 'processName': row['c_process_name'],
            'code': code, 'message': message,
        }
        if code == 'ROUTE_DURATION_MISSING' and len(candidates) == 1:
            conflicts[task_id, code, message]['resourceId'] = candidates[0]['c_resource_id']
    return list(conflicts.values())


def rolling_planning_tasks(db, rows):
    tasks=[]
    grade_cache={}
    for row in rows:
        constraints=row.get('_constraints') or row.get('j_process_constraints') or {}
        if isinstance(constraints, str):
            try:
                constraints=json.loads(constraints)
            except json.JSONDecodeError:
                constraints={}
        customer_id=row.get('c_customer_id')
        if customer_id not in grade_cache:
            grade_cache[customer_id]=current_customer_grade(db,customer_id,row.get('c_customer_grade_snapshot'))
        duration=max(1,ceil(row['_duration'].total_seconds()/60))
        tasks.append({
            'task_id': str(row['c_task_id']),
            'order_id': str(row['c_order_id']),
            'process_id': str(row['c_order_process_id']),
            'product_id': row.get('c_product_id'),
            'quantity': float(row.get('_remaining') or row.get('n_plan_quantity') or 0),
            'remaining_quantity': float(row.get('_remaining') or row.get('n_plan_quantity') or 0),
            'duration_minutes': duration,
            'due_time': row.get('d_customer_due_time'),
            'earliest_start': row.get('d_expected_arrival_time'),
            'movable': True,
            'metadata': {
                'constraints': constraints,
                'route_snapshot': row.get('_route_snapshot', {}),
                'route_handoff_at': (row.get('j_schedule_details') or {}).get('routeHandoffAt'),
                'specification': row.get('c_specification'),
                'customer_grade': grade_cache[customer_id],
                'urgent': bool(row.get('b_urgent')),
                'process_code': row.get('c_process_code'),
                'process_name': row.get('c_process_name'),
                'resource_duration_minutes': row.get('_device_durations', {}),
                'resource_setup_minutes': row.get('_device_setups', {}),
                'resource_changeover_minutes': row.get('_device_changeovers', {}),
                'sequence': row.get('n_sequence_no') or 0,
            },
        })
    return tasks


def prepare_rolling_work(db, all_rows, selected_rows, split_ids, *, lock_routes=True):
    selected_ids = {row['c_task_id'] for row in selected_rows}
    rows=[dict(row) for row in selected_rows]
    previous = {}
    for row in sorted((r for r in all_rows if r['c_resource_id'] and r['d_plan_start_time'] and occupies_plan_capacity(r)),
                      key=lambda r:(r['d_plan_start_time'],r['c_task_id'])):
        rid = row['c_resource_id']
        row['_original_predecessor_task_id'] = previous.get(rid)
        previous[rid] = row['c_task_id']
    inherited_rows = [row for row in all_rows if row['c_task_id'] not in selected_ids]
    prefixes = {row['c_task_id']:reported_prefix(row) for row in rows if row['c_task_id'] in split_ids}
    inherited_rows.extend(prefixes.values())
    selected_orders = {row['c_order_id'] for row in rows}
    policies = load_order_policies(db, selected_orders, lock_routes=lock_routes)
    bindings = device_bindings(db, {row['c_process_code'] for row in rows})
    rolling_rows = []
    completed_rows = []
    # A previous confirmed split already has a factory and an external row.
    # Allocate a commitment once for the whole operation, external row first.
    commitment_left = {}
    for fixed in inherited_rows:
        if (fixed.get('j_schedule_details') or {}).get('processingMode') == 'outsource':
            _, fact = process_policy(policies.get(fixed['c_order_id']), fixed.get('c_process_name'),fixed.get('c_process_code'))
            if fact:
                key = (fixed['c_order_id'],fixed['c_order_process_id'])
                commitment_left[key] = max(0,commitment_left.get(key,fact['quantity']) - float(fixed['n_plan_quantity']))

    returned_by_order = {}
    for row in sorted(rows, key=lambda r: (r['c_order_id'], r['n_sequence_no'] or 0,
                                          not bool((r.get('j_schedule_details') or {}).get('outsourceRule',{}).get('commitmentId')),
                                          r['c_resource_id'] is not None, r['c_task_id'])):
        order_id = row['c_order_id']
        saved = row.get('j_schedule_details') or {}
        revision = dispatch_revision(row) if row['c_task_id'] not in split_ids else None
        constraints, fact = process_policy(policies.get(order_id), row['c_process_name'],
                                           row['c_process_code'], row.get('_constraints'), saved)
        standard = saved.get('routeStandardMinutes') or row['n_standard_duration']
        row['_route_snapshot'] = route_snapshot(policies.get(order_id), constraints, standard, saved.get('routePath'))
        if saved.get('mesInProgress'):
            row['_route_snapshot']['mesInProgress'] = saved['mesInProgress']
        release = returned_by_order.get(order_id)
        if release and (not row.get('d_expected_arrival_time') or release > row['d_expected_arrival_time']):
            row['d_expected_arrival_time'] = release
        remaining = rolling_remaining(row)
        if not remaining:
            if '_rolling_plan_quantity' not in row:
                completed_rows.append({**row, '_actual_completion_at':row.get('last_production_report_at') or row.get('_actual_completion_at')})
            continue
        if fact:
            key = (order_id,row['c_order_process_id'])
            quantity = min(remaining, commitment_left.get(key, fact['quantity']))
            commitment_left[key] = commitment_left.get(key, fact['quantity']) - quantity
            fact = {**fact, 'quantity':quantity}
        parts = committed_parts(remaining, constraints, fact)
        if revision:
            parts = [(remaining, {**constraints,'outsourceRule':{'mode':'自制'}})]
        if fact and fact['status'] in RECEIVED and fact['returnedAt']:
            returned_by_order[order_id] = max(fact['returnedAt'], release) if release else fact['returnedAt']
        for index,(quantity,part_constraints) in enumerate(parts):
            part = {**row, '_source_task_id':row['c_task_id']}
            if revision:
                part['_mes_revision'] = revision
            if row['c_task_id'] in prefixes:
                # Give the new task a distinct solver node. Its production may
                # resume only after the preserved reported portion is finished.
                prefix = prefixes[row['c_task_id']]
                resume = prefix['d_plan_end_time']
                part['d_expected_arrival_time'] = max(resume, part.get('d_expected_arrival_time') or resume)
                part['c_task_id'] = new_id('remainder')
                part['_rolling_split'] = split_tag(row, 'remaining')
            else:
                if (saved.get('rollingSplit') or {}).get('part') == 'remaining':
                    part['_rolling_split'] = saved['rollingSplit']
                if len(parts)>1 and index:
                    part['c_task_id'] = new_id('split')
            duration = duration_for_quantity(standard, part_constraints, quantity,
                                             row['n_planned_quantity'] or row['n_order_quantity'])
            process_bindings = bindings.get(row['c_process_code'], [])
            times,setups = device_times(process_bindings, quantity, part_constraints)
            if not duration:
                part_constraints = ({**part_constraints, 'taktResources':list(times)} if times
                                    else {**part_constraints, 'inhouseUnavailable': True})
            part.update(_constraints=part_constraints, _remaining=quantity,
                        _duration=timedelta(minutes=max(1,duration or min(times.values(),default=1))),
                        _device_durations=times,_device_setups=setups,
                        _device_changeovers=device_changeovers(process_bindings))
            rolling_rows.append(part)
    return rolling_rows, [*inherited_rows, *completed_rows], [*prefixes.values(), *completed_rows]


def replanned_details(row, solved):
    details = schedule_details(solved)
    if row.get('_rolling_split'):
        details['rollingSplit'] = row['_rolling_split']
    if row.get('_mes_revision'):
        details['mesRevision'] = row['_mes_revision']
        details['executionSourceTaskIds'] = inherited_details(row)['executionSourceTaskIds']
    return details


def unchanged_dispatch(row, solved):
    if not row.get('_mes_revision'):
        return False
    original = fixed_task_facts(row)
    return (solved['resource_id'], solved['start'], solved['end'], solved['setup_start'], solved['quantity']) == (
        original['resource_id'], original['start'], original['end'], original['setup_start'], float(row['n_plan_quantity']))


def rolling_changes(tasks, sources):
    orders = set()
    count = 0
    for task in tasks:
        source = sources.get(task['task_id'])
        if source is None:
            continue
        facts = fixed_task_facts(source)
        if (task['resource_id'], task['start'], task['end'], task['setup_start'], task['quantity']) != (
                facts['resource_id'], facts['start'], facts['end'], facts['setup_start'], float(source['n_plan_quantity'])):
            orders.add(task['order_id'])
            count += 1
    return len(orders), count


def insert_inherited_task(db, vid, row):
    db.execute(text("""insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
        values (:task,:ver,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,:expected,cast(:details as jsonb))"""),
        {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':row['c_resource_id'],
         'start':row['d_plan_start_time'],'end':row['d_plan_end_time'],'qty':row['n_plan_quantity'],
         'status':row['c_task_status'], 'reason':row['c_freeze_reason'],
         'frozen':row['b_frozen'],'expected':row.get('n_expected_version') or 1,'details':json.dumps(inherited_details(row))})
