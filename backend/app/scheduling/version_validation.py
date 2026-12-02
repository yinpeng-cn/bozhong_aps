"""Recheck executable plans before manual save and formal adoption."""
from collections import defaultdict, deque
from datetime import timedelta
from itertools import product, groupby
from math import ceil, isfinite

from sqlalchemy import text

from .constraint_model import (ConstraintService, as_constraints, eligible_tool_instances, load_tool_instances,
                               load_tool_process_bindings, matched_tool_groups, optional_route_tooling, possible_bound_tool_instances, tooling_requirements)
from .constraint_validator import validate_plan
from .outsource_inputs import (load_order_policies, effective_order_steps, process_policy, committed_parts,
                               route_snapshot, device_bindings, device_changeovers, device_times)
from .outsource_capacity import assess_outsource, daily_capacity_usage
from .tooling_outages import editable_inherited_tooling, saved_tooling_blocks
from .occupancy import fixed_task_facts, timestamp
from .unified_model import working_windows, working_minute
from .work_details import schedule_details
from .rolling_progress import can_split_reported, inherited_details, reported_prefix
from app.services.execution_completion import REPORT_PROGRESS_SQL
from app.services.duration import duration_for_quantity
from app.services.process_wait import inherited_process_wait_minutes, process_wait_minutes


VERSION_TASKS_SQL='''select t.*,v.c_schedule_version_type,o.c_product_id,o.c_specification,o.c_material_ready_status,o.d_expected_arrival_time,
    op.c_process_status as route_step_status,op.n_sequence_no,op.n_planned_quantity,
    exists(select 1 from t_ord_route_order_process cur where cur.c_order_id=t.c_order_id
        and cur.c_process_status<>'superseded' and cur.d_create_time>v.d_create_time) as route_steps_added,
    p.c_process_code,p.c_process_name,p.n_standard_duration,p.j_process_constraints,
    case when t.c_task_status='completed' then progress.last_production_report_at end as _actual_completion_at
    from t_aps_task_schedule_task t
    join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
    join t_ord_base_production_order o on o.c_order_id=t.c_order_id
    left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
    left join t_mst_route_process p on p.c_process_id=op.c_process_id
    left join lateral (''' + REPORT_PROGRESS_SQL + ''') progress on t.c_task_status='completed'
    where t.c_schedule_version_id=:version order by t.d_plan_start_time,t.c_task_id'''
PROTECTED={'running','in_progress','dispatched','completed','cancelled'}


def _operation(row,tools=()):
    return {'product_id':row.get('c_product_id'),'process_code':row.get('c_process_code'),
        'specification':row.get('c_specification'),
        'process_name':row.get('c_process_name'),'constraints':as_constraints(row.get('j_process_constraints')),
        'selectedToolInstances':list(tools), 'reprepare_tooling':row.get('_reprepare_tooling',False),
        'resource_setup_minutes':row.get('_resource_setup_minutes',{}),
        'resource_changeover_minutes':row.get('_resource_changeover_minutes',{})}


def _backward_work(resource,finish,minutes,db):
    """Reserve preparation in working minutes, allowing overnight suspension."""
    if minutes<=0:return finish
    # Expand until enough maintained capacity is found; missing calendars fail.
    for days in (2,7,30,90,366):
        begin=finish-timedelta(days=days)
        service=ConstraintService(db,begin,days*1440)
        windows=working_windows(service.calendar_blocks(resource),days*1440)
        left=minutes
        for a,b in reversed(windows):
            if b-a>=left:return begin+timedelta(minutes=b-left)
            left-=b-a
    return None


def _preparation_reservation(db, service, resource, previous, current, start, saved_setup=None):
    code = resource['c_resource_code']
    regular, _ = service.transition(previous, current, code)
    if regular:
        if saved_setup is None:
            opening, _ = service.transition(previous, current, code, opening=True)
            if opening < regular:
                candidate = _backward_work(resource, start, opening, db)
                if candidate is not None and 0 in ConstraintService(db, candidate, 1).shift_openings(resource):
                    return candidate, opening
        elif 0 in ConstraintService(db, saved_setup, 1).shift_openings(resource):
            regular, _ = service.transition(previous, current, code, opening=True)
    return _backward_work(resource, start, regular, db), regular


def legacy_route_mismatches(db, rows, changed_ids, policies):
    """Compare complete routes, independently of split or already-completed candidate tasks."""
    orders = {row['c_order_id'] for row in rows if row['c_task_id'] in changed_ids
              and not (row.get('j_schedule_details') or {}).get('routeRevision')
              and not (policies.get(row['c_order_id']) or {}).get('locked')}
    if not orders:
        return set()
    assigned = defaultdict(list)
    for row in db.execute(text("""select c_order_id,n_sequence_no,c_process_id from t_ord_route_order_process
        where c_order_id=any(:ids) and c_process_status<>'superseded'
        order by c_order_id,n_sequence_no"""), {'ids':list(orders)}).mappings():
        assigned[row['c_order_id']].append((row['n_sequence_no'],row['c_process_id']))
    outdated = set()
    for order_id in orders:
        expected = effective_order_steps(db, order_id, policies.get(order_id))
        if assigned[order_id] != [(row['n_sequence_no'],row['c_process_id']) for row in expected]:
            outdated.add(order_id)
    return outdated


def _verified_rolling_splits(db, rows, formal, error):
    """A protected source may be replaced only by its exact history and full residual."""
    sources = {r['c_task_id']:r for r in formal}
    groups = defaultdict(list)
    for row in rows:
        tag = (row.get('j_schedule_details') or {}).get('rollingSplit') or {}
        src = sources.get(tag.get('sourceTaskId'))
        if (row['c_schedule_version_type'] == 'rolling' and src
                and tag.get('sourceVersionId') == src['c_schedule_version_id']):
            groups[src['c_task_id']].append((tag.get('part'),row))
    if not groups:
        return {}
    progress = db.execute(text(f"""select t.c_task_id,p.* from t_aps_task_schedule_task t
        cross join lateral ({REPORT_PROGRESS_SQL}) p where t.c_task_id=any(:ids)"""),
        {'ids':list(groups)}).mappings()
    verified = {}
    for p in progress:
        source = {**sources[p['c_task_id']], **p}
        children = groups[source['c_task_id']]
        history = [r for kind,r in children if kind=='reported']
        remainder = [r for kind,r in children if kind=='remaining']
        valid = can_split_reported(source) and len(history)==1 and len(remainder)==len(children)-1 and remainder
        if valid:
            expected = reported_prefix(source)
            fields = ('c_order_id','c_order_process_id','c_resource_id','d_plan_start_time','d_plan_end_time',
                      'n_plan_quantity','c_task_status','b_frozen','c_freeze_reason','j_schedule_details')
            valid = (all(history[0][k]==expected[k] for k in fields)
                     and all(r['c_order_id']==source['c_order_id'] and r['c_order_process_id']==source['c_order_process_id']
                             and r['c_task_status']=='planned' and not r['b_frozen'] and r['n_plan_quantity']>0
                             and r['d_plan_start_time']>=expected['d_plan_end_time']
                             and not (r.get('j_schedule_details') or {}).get('executionSourceTaskIds') for r in remainder)
                     and sum(r['n_plan_quantity'] for r in remainder)+p['actual_quantity']==source['n_plan_quantity'])
        if valid:
            verified[history[0]['c_task_id']] = source
        else:
            error('ROLLING_PROGRESS_CHANGED', source, '已报工部分、实绩来源或余量与正式任务不一致，请重新生成滚动版本')
    return verified


def validate_version(db,version_id,*,proposal=None,changed_ids=None,rebuild=False):
    """Return conflicts and fresh details without mutating plan times or states.

    Inherited execution/history keeps its saved facts. All new/changed tasks,
    and their physical/precedence boundaries, are checked against the full plan.
    """
    rows=[dict(r) for r in db.execute(text(VERSION_TASKS_SQL),{'version':version_id}).mappings()]
    original_rows=[dict(row) for row in rows]
    if proposal:
        for row in rows:
            if row['c_task_id']==proposal['task_id']:
                row.update(c_resource_id=proposal['resource_id'],d_plan_start_time=timestamp(proposal['start']),d_plan_end_time=timestamp(proposal['end']))
    errors=[];details={};normalized={};by_resource=defaultdict(list);by_order=defaultdict(list)
    def error(code,row,message,**extra):errors.append({'code':code,'taskId':row['c_task_id'],'message':message,**extra})
    adopting = changed_ids is None
    reassigned_tooling = set()
    source_tool_constraints = {}
    if adopting:
        formal=db.execute(text("select t.* from t_aps_task_schedule_task t join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id where v.c_schedule_status='formal'" )).mappings().all()
        def identity(r):
            facts=fixed_task_facts(r)
            return (r['c_order_id'],r['c_order_process_id'],r['c_resource_id'],r['d_plan_start_time'],
                    r['d_plan_end_time'],r['n_plan_quantity'],r['c_task_status'],bool(r['b_frozen']),
                    facts['setup_start'],r.get('c_freeze_reason'),tuple(sorted(facts['tool_instance_ids'])))
        source_rows=formal
        inherited=defaultdict(deque)
        inherited_sources = _verified_rolling_splits(db, rows, formal, error)
        replaced = {r['c_task_id'] for r in inherited_sources.values()}
        formal_by_id = {row['c_task_id']: row for row in formal}
        editable = editable_inherited_tooling(db, formal)
        for row in rows:
            stored = row.get('j_schedule_details') or {}
            lineage = stored.get('executionSourceTaskIds') or []
            source_id = lineage[-1] if lineage else None
            if not stored.get('toolingOptional') or not isinstance(stored.get('toolInstanceIds'), list) or (
                    source_id not in formal_by_id or source_id in replaced):
                continue
            source = formal_by_id[source_id]
            target_identity, source_identity = identity(row), identity(source)
            if target_identity[:-1] != source_identity[:-1] or stored != {
                **inherited_details(source), 'toolingOptional': True, 'toolInstanceIds': stored.get('toolInstanceIds'),
            }:
                continue
            if source_id not in editable:
                if target_identity != source_identity:
                    error('PROTECTED_TASK_CHANGED', row, '已进入执行或冻结的任务不能替换工装')
                continue
            inherited_sources[row['c_task_id']] = source
            replaced.add(source_id)
            if target_identity != source_identity or not (source.get('j_schedule_details') or {}).get('toolingOptional'):
                reassigned_tooling.add(row['c_task_id'])
                source_tool_constraints[row['c_task_id']] = (source.get('j_schedule_details') or {}).get(
                    'routeConstraints', row.get('j_process_constraints'))
        for row in formal:
            if row['c_task_id'] not in replaced:
                inherited[identity(row)].append(row)
        changed_ids=set()
        for row in rows:
            if row['c_task_id'] in inherited_sources:
                continue
            key=identity(row)
            if inherited[key]:inherited_sources[row['c_task_id']]=inherited[key].popleft()
            else:changed_ids.add(row['c_task_id'])
        for remaining in inherited.values():
            for row in remaining:
                if row['c_task_status'] in PROTECTED or row['b_frozen']:
                    error('PROTECTED_TASK_MISSING',row,'候选版本不能遗漏正式计划中的执行任务或冻结任务')
    else:
        changed_ids=set(changed_ids)
        source_rows=original_rows
        inherited_sources={row['c_task_id']:row for row in original_rows if row['c_task_id'] not in changed_ids}
    source_chains=defaultdict(list);source_predecessors={}
    for row in source_rows:source_chains[row['c_resource_id']].append(row)
    for chain in source_chains.values():
        chain.sort(key=lambda r:(r['d_plan_start_time'],r['c_task_id']))
        previous_id=None
        for row in chain:
            source_predecessors[row['c_task_id']]=previous_id
            previous_id=row['c_task_id']
    for row in rows:
        if row['c_task_id'] in changed_ids and (row['c_task_status'] in PROTECTED or row['b_frozen']):
            error('PROTECTED_TASK_CHANGED',row,'已执行、已派工或冻结任务必须完整继承正式计划，不能更改执行事实')
    resources={r['c_resource_id']:dict(r) for r in db.execute(text('select * from t_res_base_resource')).mappings()}
    if adopting:
        inherited_planned = [row for row in rows if row['c_task_id'] not in changed_ids and row.get('c_resource_id')
                             and inherited_sources[row['c_task_id']]['c_task_id'] in editable]
        blocks = saved_tooling_blocks(db, [row['c_task_id'] for row in inherited_planned])
        for row in inherited_planned:
            if message := blocks.get(row['c_task_id']):
                error('TOOLING_UNAVAILABLE', row, message)
    tool_instances=load_tool_instances(db) if changed_ids or reassigned_tooling else {}
    tool_bindings=load_tool_process_bindings(db) if changed_ids or reassigned_tooling else {}
    possible_occupancy={}
    device_process_bindings={}
    policies = load_order_policies(db, {row['c_order_id'] for row in rows})
    outdated = legacy_route_mismatches(db, rows, changed_ids, policies) if adopting else set()
    outside_loads = defaultdict(list)
    for row in rows:
        task=row['c_task_id'];facts=fixed_task_facts(row);normalized[task]=facts
        stored = row.get('j_schedule_details') or {}
        row['_reprepare_tooling'] = stored.get('toolingReprepared', False) or (
            task in changed_ids and (rebuild or row['c_schedule_version_type'] in ('rolling','manual_adjust','rollback')))
        external = stored.get('processingMode') == 'outsource'
        if not facts['start'] or not facts['end'] or facts['end']<facts['start'] or (facts['end']==facts['start'] and not external):
            error('TASK_TIME_INVALID',row,'任务时间范围无效');continue
        if row.get('n_sequence_no') is not None and row['c_task_status']!='cancelled':
            by_order[row['c_order_id']].append(row)
        policy = policies.get(row['c_order_id']) or {}
        if task in changed_ids and (row['c_order_id'] in outdated or row.get('route_step_status') == 'superseded' or
                (stored.get('routeRevision') and stored['routeRevision'] != policy.get('revision')) or
                (not stored.get('routeRevision') and row.get('route_steps_added'))):
            error('ROUTE_VARIANT_CHANGED',row,'订单的工艺配置或工序顺序已变化，请按当前生效工艺重新排程')
        constraints, fact = process_policy(policy, row.get('c_process_name'), row.get('c_process_code'),
                                           row.get('j_process_constraints'), stored)
        if task not in changed_ids:
            constraints = {**stored.get('routeConstraints', constraints), 'toolingOptional': True}
            constraints.update(stored.get('routeTiming') or {})
        if (task not in changed_ids or policy.get('locked')) and 'routeStandardMinutes' in stored:
            row['n_standard_duration'] = stored['routeStandardMinutes']
        row['_route_snapshot'] = route_snapshot(policy, constraints, row['n_standard_duration'], stored.get('routePath'))
        row['j_process_constraints'] = constraints
        if external:
            rule = stored.get('outsourceRule') or {}
            if task in changed_ids:
                if row['c_resource_id'] is not None:
                    error('OUTSOURCE_RESOURCE_INVALID',row,'委外工序不能分配厂内设备')
                parts = committed_parts(float(row['n_planned_quantity'] or row['n_plan_quantity']), constraints, fact)
                expected = next((part.get('outsourceRule') for _,part in parts
                                 if (part.get('outsourceRule') or {}).get('mode') in ('可委外','必须委外')
                                 and part['outsourceRule'].get('commitmentId')==rule.get('commitmentId')),{})
                spec, issue = assess_outsource(expected, _operation(row), float(row['n_plan_quantity']),
                                               int((facts['end']-facts['start']).total_seconds() // 60))
                if not spec or any(rule.get(key)!=expected.get(key) for key in ('mode','leadTimeDays','capacityPerDay','maxQty','capacityKey','commitmentId')):
                    error('OUTSOURCE_RULE_CHANGED',row,issue[1] if issue else '委外规则或确认记录已变化，请重新排程')
                elif facts['end']-facts['start'] != timedelta(minutes=spec[1]):
                    error('OUTSOURCE_LEAD_TIME',row,'委外开始到预计回厂的时长应等于维护的提前期')
                if row.get('d_expected_arrival_time') and facts['start'] < row['d_expected_arrival_time']:
                    error('MATERIAL_ARRIVAL_VIOLATION',row,'委外不能早于预计到料时间')
                if row.get('c_material_ready_status') not in ('READY','齐套','已齐套'):
                    error('MATERIAL_NOT_READY',row,'订单尚未人工确认齐套')
            if row['c_task_status']!='cancelled':
                for day,load in daily_capacity_usage(facts['start'],row['n_plan_quantity'],rule).items():
                    outside_loads[(rule.get('capacityKey') or rule.get('supplier'),day)].append((row,load))
            facts['details'] = {**stored,**row['_route_snapshot'],'start':facts['start'].isoformat(),'setupStart':facts['start'].isoformat(),
                                'end':facts['end'].isoformat()}
            facts['setup_start'] = facts['start']
            if task in changed_ids:details[task]=facts['details']
            continue
        if task in changed_ids and (constraints.get('outsourceRule') or {}).get('mode')=='必须委外':
            error('OUTSOURCE_REQUIRED',row,'必须委外工序不能排在厂内设备上')
        by_resource[row['c_resource_id']].append(row)
    for (channel,day),lots in outside_loads.items():
        if sum(load for _,load in lots)>1:
            for row,_ in lots:
                if row['c_task_id'] in changed_ids:
                    error('OUTSOURCE_CAPACITY_EXCEEDED',row,f'{day} 的委外数量超过渠道日承接能力')
    changed_facts=[normalized[t] for t in changed_ids if t in normalized and normalized[t]['resource_id']
                   and normalized[t]['start'] and normalized[t]['end']]
    bindings_by_process = {
        code: {binding['c_resource_id']: binding for binding in bindings}
        for code, bindings in device_bindings(db, {row.get('c_process_code') for row in rows}).items()
    }
    for row in rows:
        facts=normalized[row['c_task_id']]
        if (row.get('j_schedule_details') or {}).get('processingMode') == 'outsource':
            continue
        device_process_bindings[row['c_task_id']] = bindings_by_process.get(
            row.get('c_process_code'), {}).get(row.get('c_resource_id'))
        if row['c_task_id'] not in changed_ids and not facts['tool_instance_ids'] and row['c_task_status']!='cancelled':
            operation=_operation(row)
            if optional_route_tooling(operation['constraints']):
                continue
            required,groups=tooling_requirements(operation)
            if facts['start'] and facts['end'] and any(facts['setup_start']<other['end'] and facts['end']>other['setup_start'] for other in changed_facts):
                if required or groups:
                    error('FORMAL_TOOLING_FACTS_MISSING',row,'继承任务缺少物理工装占用记录，请确认工装并重新排程')
            if not required and not groups:
                possible_occupancy[row['c_task_id']]=possible_bound_tool_instances(
                    db,tool_instances,tool_bindings,operation,resources.get(row['c_resource_id']))
    def validate_handoff(after, handoff, predecessor_id=None):
        task = after['c_task_id']
        stored = after.get('j_schedule_details') or {}
        binding = device_process_bindings.get(task)
        if task not in changed_ids:
            wait = inherited_process_wait_minutes(stored, binding)
        else:
            wait = 0 if stored.get('processingMode') == 'outsource' else process_wait_minutes(binding)
        gap = (after['d_plan_start_time'] - handoff).total_seconds()
        context = {'predecessorTaskId': predecessor_id} if predecessor_id else {}
        if gap < 0:
            error('PRECEDENCE_VIOLATION',after,'后工序不能早于前工序完成',**context)
        elif gap < wait * 60:
            error('PROCESS_WAIT_INSUFFICIENT', after, '前工序完成后尚未达到本工序的工艺等待时间',
                  requiredWaitMinutes=wait, **context)

    for row in rows:
        stored = row.get('j_schedule_details') or {}
        if row['c_task_id'] in changed_ids and stored.get('routeHandoffAt'):
            validate_handoff(row, timestamp(stored['routeHandoffAt']))
    for chain in by_order.values():
        chain.sort(key=lambda r:(r['n_sequence_no'],r['c_task_id']))
        stages = [list(group) for _,group in groupby(chain,key=lambda r:r['n_sequence_no'])]
        for previous_stage,next_stage in zip(stages,stages[1:]):
            for before,after in product(previous_stage,next_stage):
                if {before['c_task_id'],after['c_task_id']}&changed_ids:
                    actual_return = (before.get('j_schedule_details') or {}).get('returnedAt')
                    handoff = timestamp(actual_return or before.get('_actual_completion_at')) or before['d_plan_end_time']
                    validate_handoff(after, handoff, before['c_task_id'])
    for resource_id,chain in by_resource.items():
        chain.sort(key=lambda r:(r['d_plan_start_time'],r['c_task_id']))
        previous=None
        for row in chain:
            task=row['c_task_id'];facts=normalized[task];resource=resources.get(resource_id)
            binding_for_row=device_process_bindings[task]
            if binding_for_row and resource:
                row['_resource_setup_minutes'] = {resource['c_resource_code']:binding_for_row.get('n_setup_minutes')}
                row['_resource_changeover_minutes'] = device_changeovers([binding_for_row])
            if task not in changed_ids:
                # Also recheck the successor left behind when its original
                # predecessor moves to another machine or a later position.
                source=inherited_sources.get(task)
                expected_previous=source_predecessors.get(source['c_task_id']) if source else None
                actual_previous=inherited_sources.get(previous['c_task_id'],{}).get('c_task_id') if previous else None
                boundary_changed=bool(previous and previous['c_task_id'] in changed_ids) or expected_previous!=actual_previous
                if resource and task in reassigned_tooling and facts['tool_instance_ids']:
                    op = _operation(row)
                    op['constraints'] = as_constraints(source_tool_constraints[task])
                    required, alternatives = tooling_requirements(op, tool_bindings)
                    requested = {key:tool_instances[key] for key in required.union(*alternatives) if key in tool_instances}
                    allowed = eligible_tool_instances(db, requested, {**op, 'resource_id': resource_id,
                        'resource_code': resource['c_resource_code'], 'workshop_code': resource['c_workshop_code']})
                    allowed_instances = {i for values in allowed.values() for i in values}
                    span = max(1, ceil((facts['end'] - facts['setup_start']).total_seconds() / 60))
                    service = ConstraintService(db, facts['setup_start'], span)
                    if any(tool not in allowed_instances
                           or service.tooling_unavailable_blocks(tool) for tool in facts['tool_instance_ids']):
                        error('TOOLING_UNAVAILABLE', row, '替换后的工装已不可用或与该工序、机台不匹配，请重新排程')
                    boundary_changed = True
                if previous and previous['c_task_id'] in reassigned_tooling:
                    boundary_changed = boundary_changed or bool(normalized[previous['c_task_id']]['tool_instance_ids'])
                if boundary_changed and resource:
                    before=normalized[previous['c_task_id']] if previous else None
                    service=ConstraintService(db,facts['start'],1)
                    occupied,_ = _preparation_reservation(db, service, resource,
                        _operation(previous,before['tool_instance_ids']) if previous else {},
                        _operation(row,facts['tool_instance_ids']), facts['start'], facts['setup_start'])
                    if occupied is None or before and occupied<before['end']:
                        error('DEBUG_TIME_REQUIRED',row,'调整后未给后续任务保留足够的工作调试时间')
                    elif facts['setup_start']>occupied:
                        error('SUCCESSOR_SETUP_RESCHEDULE_REQUIRED',row,'后续任务的准备占用不足，请将后续任务一起重新排程')
                previous=row;continue
            if not resource or not resource.get('b_enabled') or resource['c_resource_status']!='available' or not resource.get('c_workshop_code'):
                error('RESOURCE_UNAVAILABLE',row,'设备不存在、未启用、无车间或当前不可用');previous=row;continue
            operation=_operation(row)
            span=max(1,ceil((facts['end']-facts['start']).total_seconds()/60))
            service=ConstraintService(db,facts['start'],span)
            if not service.candidate_resources(operation,row.get('c_product_id'),[resource]):
                error('RESOURCE_CAPABILITY_MISMATCH',row,'设备不具备产品或工序能力')
            standard=row.get('n_standard_duration');quantity=float(row.get('n_plan_quantity') or 0)
            full=float(row.get('n_planned_quantity') or quantity)
            constraints = as_constraints(row.get('j_process_constraints'))
            if not isfinite(quantity) or quantity <= 0 or not isfinite(full) or full <= 0:
                error('ROUTE_DURATION_MISSING',row,'缺少有效工序、标准工时或计划数量');previous=row;continue
            durations, _ = device_times([binding_for_row] if binding_for_row else [], quantity, constraints)
            required = durations.get(resource_id) or duration_for_quantity(standard, constraints, quantity, full)
            if required <= 0:
                error('ROUTE_DURATION_MISSING',row,'缺少有效工序、标准工时或计划数量');previous=row;continue
            windows=working_windows(service.calendar_blocks(resource),span)
            worked=working_minute(windows,(facts['end']-facts['start']).total_seconds()/60)
            if worked+1e-7<required:
                error('PROCESSING_TIME_INSUFFICIENT',row,f'有效生产工时不足，至少需要{required}分钟',requiredMinutes=required,workingMinutes=worked)
            # Both endpoints must be on the working clock. Night closures can
            # suspend a long operation, while shutdown/fault intervals cannot.
            if not windows or windows[0][0]>0 or windows[-1][1]<(facts['end']-facts['start']).total_seconds()/60:
                error('WORKING_CALENDAR_VIOLATION',row,'生产开始或结束落在设备所属车间的非工作时段')
            arrival=row.get('d_expected_arrival_time')
            if arrival and facts['start']<arrival:error('MATERIAL_ARRIVAL_VIOLATION',row,'生产不能早于预计到料时间')
            if row.get('c_material_ready_status') not in ('READY','齐套','已齐套'):
                error('MATERIAL_NOT_READY',row,'订单尚未人工确认齐套')
            required_tools,or_groups=tooling_requirements(operation,tool_bindings)
            scoped={**operation,'workshop_code':resource['c_workshop_code'],'resource_code':resource['c_resource_code'],'resource_id':resource_id}
            requested={tool:tool_instances[tool] for tool in required_tools.union(*or_groups) if tool in tool_instances}
            eligible=eligible_tool_instances(db,requested,scoped)
            allowed_groups = matched_tool_groups(required_tools, or_groups, eligible)
            optional = optional_route_tooling(operation['constraints'])
            if optional:
                allowed_groups = [group for group in allowed_groups if group]
            existing=facts['tool_instance_ids']
            if rebuild:
                choices = [sorted(group, key=lambda tool:(tool not in existing,tool)) + ([None] if optional else [])
                           for group in allowed_groups]
                combinations = product(*choices)
                if optional:
                    combinations = sorted(combinations, key=lambda tools:tools.count(None))
                options = [tuple(dict.fromkeys(tool for tool in selected if tool is not None)) for selected in combinations]
            else:
                valid = set(existing) <= set().union(*allowed_groups)
                if not optional:
                    valid = valid and all(set(existing) & group for group in allowed_groups)
                options = [tuple(existing)] if valid else []
            if not options:
                error('TOOLING_UNAVAILABLE',row,'工序缺少符合设备、产品和工序要求的物理工装实例');previous=row;continue
            chosen=None
            for tools in options:
                before=normalized[previous['c_task_id']] if previous else None
                setup,gap = _preparation_reservation(db, service, resource,
                    _operation(previous,before['tool_instance_ids']) if previous else {}, _operation(row,tools),
                    facts['start'], facts['setup_start'] if not rebuild else None)
                if setup is None or before and setup<before['end']:continue
                if not rebuild and facts['details']:
                    # Solver facts may reserve extra preparation. Never hide a
                    # gap between the saved occupancy and a newly-required setup.
                    if facts['setup_start']>setup:continue
                    if facts['setup_start']<setup:
                        # Adoption keeps the reviewed reservation. Replanning builds
                        # a new one using the current preparation rule.
                        gap=max(gap, int(facts['details'].get('setupMinutes') or 0))
                    setup=facts['setup_start']
                busy_span=max(1,ceil((facts['end']-setup).total_seconds()/60))
                busy=ConstraintService(db,setup,busy_span)
                if busy.unavailable_blocks(resource_id):continue
                unavailable=False
                for tool in tools:
                    if busy.tooling_unavailable_blocks(tool):unavailable=True;break
                    for other_id,other in normalized.items():
                        if other_id==task or not (tool in other['tool_instance_ids'] or tool in possible_occupancy.get(other_id,())):continue
                        if other['setup_start']<facts['end'] and other['end']>setup:unavailable=True;break
                    if unavailable:break
                if not unavailable:
                    chosen=(list(tools),setup,gap);break
            if chosen is None:
                error('SETUP_OR_TOOLING_CONFLICT',row,'准备时间不足，或设备/物理工装在该时段被占用或停用');previous=row;continue
            tools,setup,gap=chosen
            facts.update(tool_instance_ids=tools,setup_start=setup)
            segments=[{'start':facts['start']+timedelta(minutes=a),'end':min(facts['end'],facts['start']+timedelta(minutes=b))} for a,b in windows]
            details[task]=schedule_details({'timing_constraints':operation['constraints'], 'route_snapshot':row['_route_snapshot'],
                'route_handoff_at':(row.get('j_schedule_details') or {}).get('routeHandoffAt'),
                'process_wait_minutes':process_wait_minutes(binding_for_row),
                'reprepare_tooling':bool(row['_reprepare_tooling'] and tools),'resource_id':resource_id,'workshop_code':resource['c_workshop_code'],
                'start':facts['start'],'end':facts['end'],'processing_minutes':worked,'setup_minutes':gap,
                'setup_start':setup,'tool_instance_ids':tools,'work_segments':segments})
            stored = row.get('j_schedule_details') or {}
            for key in ('rollingSplit','executionSourceTaskIds','independentFreeze'):
                if key in stored:
                    details[task][key] = stored[key]
            previous=row
    capacity=validate_plan(list(normalized.values()))
    for conflict in capacity['errors']:
        affected = set(conflict.get('taskIds') or [])
        if affected & changed_ids or (conflict['code'] == 'TOOLING_OVERLAP' and affected & reassigned_tooling):
            errors.append(conflict)
    return {'valid':not errors,'errors':errors,'details':details}
