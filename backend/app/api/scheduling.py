from app.services.order_quantity import below_minimum_order_quantity
from app.services.execution_completion import (
    COMPLETION_TOLERANCE, TOLERANCE_COMPLETION_REASON, REPORT_PROGRESS_SQL,
    report_completion_reason, remaining_to_schedule,
)
from app.services.workshop_binding import process_workshops
from datetime import datetime, timezone, timedelta
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.config.automation import automation_schedule
from app.schemas.api import ScheduleRunRequest, AdoptRequest, RollingRequest
from app.security import get_current_user, require_permission
from app.scheduling.engine import run_schedule
from app.scheduling.outsource_inputs import route_snapshot, effective_order_steps, load_order_policies, outside_allowed, process_policy, committed_parts, device_bindings, device_changeovers, device_times, RECEIVED, dispatch_blocks
from app.services.duration import duration_for_quantity
from app.services.ids import new_id
from app.services.adoption_baseline import current_adoption_baseline, save_adoption_baseline, lock_adoption_state, require_current_baseline, lock_plan_writer
from app.services.customer_grade import current_customer_grade
from app.scheduling.work_details import schedule_details, valid_schedule_details
from app.scheduling.constraint_model import ConstraintService, default_tool_changeover_minutes, resolve_transition_minutes, describe_tooling_conflicts
from app.scheduling.configuration_diagnostics import ConfigurationDiagnostics, formal_tooling_issues, missing_route_issue, process_target, tooling_issue
from app.scheduling.outsource_capacity import assess_outsource
from app.scheduling.transition_lookup import TransitionLookup
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import UnifiedCPSATSolver
import json
from math import ceil
from app.scheduling.version_validation import validate_version
from app.scheduling.rolling_progress import can_split_reported, inherited_details, reported_prefix, split_tag

ROLLING_PROTECTED_STATUSES = frozenset({'completed', 'cancelled', 'in_progress', 'running', 'dispatched', 'paused'})


def rolling_task_selection(all_rows, requested_task_ids=None, allow_dispatched_ids=None):
    """Return movable rolling tasks while keeping protected work inherited."""
    rows = [dict(row) for row in all_rows]
    by_id = {str(row['c_task_id']): row for row in rows}
    requested = None if requested_task_ids is None else {str(task_id) for task_id in requested_task_ids}
    eligible_order = lambda row: not below_minimum_order_quantity(row.get('n_order_quantity')) and row.get('_order_status') != 'source_excluded' and not row.get('_source_excluded')
    split_ids = set(allow_dispatched_ids or ()) & (requested or set())
    def movable(row):
        return eligible_order(row) and ((str(row['c_task_id']) in split_ids and can_split_reported(row)) or (
            row['c_task_status'] not in ROLLING_PROTECTED_STATUSES and not row.get('b_frozen')
            and not row.get('report_event_count')))
    missing = sorted(requested - set(by_id)) if requested is not None else []
    requested_rows = [by_id[i] for i in (requested or ()) if i in by_id]
    blocked = sorted(row['c_task_id'] for row in requested_rows if not movable(row))
    selected_orders = ({row['c_order_id'] for row in requested_rows} if requested is not None else
                       {row['c_order_id'] for row in rows if movable(row)})
    # Work already reported at a route step has a fixed position. Preserve
    # upstream steps when rescheduling only that step's outstanding work.
    first = {}
    split_orders = {by_id[i]['c_order_id'] for i in split_ids if i in by_id}
    for row in requested_rows:
        if row['c_order_id'] not in split_orders:
            continue
        order, seq = row['c_order_id'], row.get('n_sequence_no') or 0
        first[order] = min(first.get(order,seq),seq)
    selected_ids = {row['c_task_id'] for row in rows if movable(row) and row['c_order_id'] in selected_orders
                    and (row.get('n_sequence_no') or 0) >= first.get(row['c_order_id'],0)}
    return selected_ids, selected_orders, missing, blocked


def _solve_rolling_unified(db, rows, inherited_rows, started):
    """Solve rolling work with the same model used by primary and promise."""
    resources=[dict(row) for row in ConstraintService(db, started, 1440).resources(require_workshop=True)]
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
                'resource_duration_minutes': row.get('_device_durations', {}),
                'resource_setup_minutes': row.get('_device_setups', {}),
                'resource_changeover_minutes': row.get('_device_changeovers', {}),
                'sequence': row.get('n_sequence_no') or 0,
            },
        })
    fixed_rows=[dict(row) for row in inherited_rows]
    original_chains={}
    for row in [*rows,*fixed_rows]:original_chains.setdefault(row['c_resource_id'],[]).append(row)
    previous_by_task={}
    for chain in original_chains.values():
        previous=None
        for row in sorted(chain,key=lambda r:(r['d_plan_start_time'],r['c_task_id'])):
            previous_by_task[row['c_task_id']]=previous
            previous=row['c_task_id']
    for row in fixed_rows:
        row.setdefault('_original_predecessor_task_id', previous_by_task[row['c_task_id']])
    snapshot=build_planning_snapshot(
        process_workshops=process_workshops(db),
        data_baseline_id='rolling-runtime', rule_version_id='rolling-runtime',
        tasks=tasks, resources=resources,
        formal_occupancy=fixed_rows, allow_empty=True,
    )
    release_minutes=max([0]+[max(0,(task['earliest_start']-started).total_seconds()/60) for task in tasks if task.get('earliest_start')])
    planning_minutes=sum(task['duration_minutes'] for task in tasks)
    selected_orders={task['order_id'] for task in tasks}
    inherited_release=max([0]+[max(0,(row['d_plan_end_time']-started).total_seconds()/60)
        for row in fixed_rows if row['c_order_id'] in selected_orders])
    horizon=max(14*1440,planning_minutes*4)+ceil(max(release_minutes,inherited_release))+1
    result=UnifiedCPSATSolver(db, started, horizon, max_time_seconds=30, workers=8).solve(snapshot, scenario_policy('rolling'))
    if result.status not in ('optimal', 'feasible', 'timeout_with_solution'):
        tooling_conflict=next((conflict for conflict in result.conflicts
                               if conflict.get('code') in ('TOOLING_UNAVAILABLE','FORMAL_TOOLING_FACTS_MISSING')), None)
        raise HTTPException(409, detail={
            'code':'ROLLING_INFEASIBLE',
            'message':tooling_conflict['message'] if tooling_conflict else '滚动排程在班次、停机、设备或工装约束下无可行解',
            'solverStatus':result.status,
            'conflicts':result.conflicts,
        })
    by_id={item['task_id']: item for item in result.tasks}
    for row in inherited_rows:
        if tooling := result.inherited_tooling.get(row['c_task_id']):
            row['j_schedule_details'] = {**(row.get('j_schedule_details') or {}), **tooling}
    for row in rows:
        row['_solved'] = by_id[row['c_task_id']]
    return [(row, by_id[row['c_task_id']]['resource_id'], by_id[row['c_task_id']]['start'], by_id[row['c_task_id']]['end']) for row in rows]

def _solve_rolling_cp_sat(db, rows, inherited_rows, started):
    """Compatibility name for the single shared rolling solver entry point."""
    return _solve_rolling_unified(db, rows, inherited_rows, started)


router=APIRouter(prefix='/aps',tags=['scheduling'])


@router.get('/schedule-readiness')
def schedule_readiness(
    order_ids: list[str] = Query(..., min_length=1),
    db: Session = Depends(get_db),
    user=Depends(require_permission('SCHEDULE_RUN', action='read')),
    formal_task_ids: Annotated[list[str] | None, Query()] = None,
):
    """Validate the cheap, deterministic prerequisites before starting CP-SAT.

    The scheduler deliberately refuses to invent a duration when a route only
    has a process name or ``按设备能力`` placeholder.  The old UI discovered
    that only after opening a candidate version, which made a missing工时 look
    like a slow or unavailable APS service.  This endpoint keeps the same
    source tables and rules as ``run_schedule`` but performs no writes and
    returns the exact processes that need maintenance.
    """
    requested = list(dict.fromkeys(str(item).strip() for item in order_ids if str(item).strip()))
    if not requested:
        raise HTTPException(422, detail={'code': 'ORDER_IDS_REQUIRED', 'message': '至少选择一条待排产订单'})

    policy_ids = db.execute(text('select c_order_id from t_ord_base_production_order where c_order_id=any(:ids) or c_order_no=any(:ids)'), {'ids':requested}).scalars().all()
    policies = load_order_policies(db, policy_ids, lock_routes=False)
    progress_rows = db.execute(text("""select coalesce(e.c_order_id,t.c_order_id) as order_id,
            coalesce(e.c_order_process_id,t.c_order_process_id) as process_id,sum(e.n_report_quantity) as actual
        from t_mes_actual_execution e left join t_aps_task_schedule_task t on t.c_task_id=e.c_task_id
        where coalesce(e.c_order_id,t.c_order_id)=any(:ids) and e.c_event_type in ('report','completed')
        group by 1,2"""), {'ids': policy_ids}).mappings()
    progress = {(r['order_id'], r['process_id']): r['actual'] or 0 for r in progress_rows}
    max_lead = ((datetime.max.date() - datetime.now(timezone.utc).date()).days - 2) * 1440
    diagnostics = None
    items = []
    for order_id in requested:
        order = db.execute(text('''select c_order_id,c_order_no,c_route_id,c_route_code,c_product_id,c_specification,
                n_order_quantity,c_material_ready_status,b_locked,c_order_status,b_source_excluded
            from t_ord_base_production_order
            where c_order_id=:id or c_order_no=:id
            limit 1'''), {'id': order_id}).mappings().first()
        item = {'orderId': order_id, 'ready': False, 'missingProcesses': [], 'configIssues': []}
        if not order:
            item.update({'reasonCode': 'ORDER_NOT_FOUND', 'reason': '订单不存在'})
            items.append(item)
            continue
        policy = policies.get(order['c_order_id']) or {}
        item.update({
            'routeVariant':policy.get('variant'), 'effectiveRouteId':policy.get('effectiveRoute'),
            'orderId': order['c_order_id'],
            'orderNo': order['c_order_no'],
            'routeId': policy.get('route') or order.get('c_route_id'),
            'routeCode': order.get('c_route_code'), 'productId': order.get('c_product_id'),
        })
        if not order['b_locked']:
            item.update({'reasonCode': 'ORDER_NOT_LOCKED', 'reason': '订单尚未锁定'})
            items.append(item)
            continue
        if order['b_source_excluded'] or str(order.get('c_order_status') or '').lower() in {'scheduled','dispatched','partially_dispatched','running','completed','cancelled','source_excluded'}:
            item.update({'reasonCode': 'ORDER_STATE_BLOCKED', 'reason': '订单已进入执行链路，不能重复排产'})
            items.append(item)
            continue
        if below_minimum_order_quantity(order.get('n_order_quantity')):
            item.update({'reasonCode': 'ORDER_QUANTITY_BELOW_MINIMUM', 'reason': '订单数量小于500，不参与排程'})
            items.append(item)
            continue
        if order.get('c_material_ready_status') not in ('READY','齐套','已齐套'):
            item.update({'reasonCode': 'MATERIAL_NOT_READY', 'reason': '物料未齐套，默认阻断排程'})
            items.append(item)
            continue

        process_rows = effective_order_steps(db, order['c_order_id'], policies.get(order['c_order_id']))
        if not process_rows:
            issue = missing_route_issue(policy.get('route'))
            item.update(reasonCode=issue['code'], reason=issue['message'], configIssues=[issue])
            items.append(item)
            continue
        if diagnostics is None:
            diagnostics = ConfigurationDiagnostics(db)
        for row in process_rows:
            saved = row.get('saved_route') or {}
            code, name = row.get('c_process_code'), row.get('c_process_name')
            constraints, commitment = process_policy(policy, name, code, row.get('j_process_constraints'), saved)
            planned = float(row.get('n_planned_quantity') or order['n_order_quantity'])
            key = (order['c_order_id'], row.get('c_order_process_id'))
            remaining = remaining_to_schedule(planned, progress.get(key, 0), key in progress)
            if remaining <= 0:
                continue
            standard = saved.get('routeStandardMinutes', row.get('n_standard_duration'))
            for quantity, part in committed_parts(remaining, constraints, commitment):
                rule = part.get('outsourceRule') or {}
                lot, error = assess_outsource(rule, {'process_code': code}, quantity, max_lead)
                if lot:
                    continue
                if error and rule.get('mode') != '可委外':
                    process = {'processId': row.get('c_process_id'), 'processCode': code, 'processName': name}
                    item['configIssues'].append({**process, 'code': error[0], 'message': error[1],
                                                 'targets': [process_target(process, 'outsource')]})
                    continue
                issues, tools = diagnostics.process_issues(row, order, part, standard)
                item['configIssues'].extend(issues)
                if tools:
                    for tool in tools:
                        tool.update(orderId=item['orderId'], orderNo=item['orderNo'], productId=item['productId'])
                    item.setdefault('toolingConflicts', []).extend(tools)
        items.append(item)

    describe_tooling_conflicts(db, [issue for item in items for issue in item.get('toolingConflicts', [])])
    for item in items:
        if item.get('reasonCode'):
            continue
        issues = item['configIssues']
        issues.extend(tooling_issue(tool) for tool in item.get('toolingConflicts', []))
        blocking = [issue for issue in issues if issue.get('required', True)]
        item['ready'] = not blocking
        if blocking:
            first = blocking[0]
            label = first.get('processName') or first.get('processCode')
            item.update(reasonCode=first['code'], reason=f"{label}：{first['message']}" if label else first['message'])
            by_step = {(v.get('processId'), v.get('processCode')): v for v in blocking}
            item['missingProcesses'] = [{key: v.get(key) for key in ('processId', 'processCode', 'processName')}
                                        for v in by_step.values()]
    blocked = [item for item in items if not item.get('ready')]
    formal_issues = formal_tooling_issues(db, list(dict.fromkeys(formal_task_ids or [])))
    return {'ready': not blocked and not formal_issues, 'items': items, 'blocked': blocked,
            'formalToolingIssues': formal_issues}

@router.post('/schedule-runs')
def schedule(body: ScheduleRunRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    return run_schedule(db,body.order_ids,body.rule_version_id,body.algorithm_mode,user['sub'],
                        pending_only=body.pending_only,source_version_id=body.source_version_id)

@router.get('/schedule-versions')
def versions(
    db: Session=Depends(get_db),
    user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read')),
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
):
    # Return the run snapshot and persisted task counts with every version.
    # The old response exposed only the version header; after a page refresh
    # the front end had no durable initial order snapshot and rendered
    # “初始快照未找到 / 0 单”, even though the candidate had been solved.
    rows=db.execute(text('''select v.c_schedule_version_id,v.c_schedule_version_no,
        v.c_schedule_version_type,v.c_schedule_status,v.c_rule_version_id,
        v.c_data_baseline_id,v.c_algorithm_run_id,v.c_created_by,
        v.n_expected_version,
        v.j_adoption_baseline is not null as b_adoption_baseline_available,
        v.d_adopted_time,v.d_create_time,
        r.c_solver_status,r.j_input_summary,r.j_output_summary,r.j_conflict_summary,
        coalesce(metrics.task_count,0) as n_task_count,
        coalesce(metrics.order_count,0) as n_order_count,
        metrics.expected_completion_time as d_expected_completion_time,
        coalesce(metrics.invalid_duration_count,0) as n_invalid_duration_count,
        coalesce(metrics.missing_schedule_facts,0) as n_missing_schedule_facts,
        (v.c_schedule_version_type='candidate' and v.c_algorithm_run_id is not null
          and coalesce(r.j_input_summary->'orders','[]'::jsonb) = '[]'::jsonb) as b_legacy_snapshot_missing,
        case when :include_order_refs then coalesce((
            select jsonb_agg(jsonb_build_object('c_order_id', related.c_order_id, 'c_order_no', o.c_order_no)
                order by coalesce(o.c_order_no, related.c_order_id), related.c_order_id)
            from (select distinct c_order_id from t_aps_task_schedule_task
                  where c_schedule_version_id=v.c_schedule_version_id) related
            left join t_ord_base_production_order o on o.c_order_id=related.c_order_id
        ),'[]'::jsonb) end as j_record_orders
        from (select * from t_aps_version_schedule_version
              order by d_create_time desc, c_schedule_version_id desc limit :limit) v
        left join t_aps_run_algorithm_run r on r.c_algorithm_run_id=v.c_algorithm_run_id
        left join lateral (
            select count(*)::integer as task_count,
                   count(distinct t.c_order_id)::integer as order_count,
                   max(t.d_plan_end_time) filter (where t.c_task_status <> 'cancelled') as expected_completion_time,
                   count(*) filter (where case
                       when jsonb_typeof(t.j_schedule_details->'processingMinutes')='number' then
                           (t.j_schedule_details->>'processingMinutes')::numeric < 0
                           or ((t.j_schedule_details->>'processingMinutes')::numeric = 0
                               and coalesce(t.j_schedule_details->>'processingMode','inhouse') <> 'outsource')
                       else coalesce(p.n_standard_duration,0) <= 0
                   end)::integer as invalid_duration_count,
                   count(*) filter (where coalesce(t.j_schedule_details,'{}'::jsonb) = '{}'::jsonb)::integer as missing_schedule_facts
            from t_aps_task_schedule_task t
            left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
            left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where t.c_schedule_version_id=v.c_schedule_version_id
        ) metrics on true
        order by v.d_create_time desc, v.c_schedule_version_id desc'''),
        {'limit': limit, 'include_order_refs': limit is not None}).mappings().all()
    return {'items':[dict(x) for x in rows]}


@router.get('/schedule-results')
def schedule_results(db: Session = Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    """Return every schedule version and every persisted task in one response.

    External integrations should use this endpoint when they need the complete
    result set.  Each task keeps ``c_schedule_version_id`` so the consumer can
    group or filter by version, workshop, resource, or order without issuing a
    request per version.
    """
    version_items = versions(db, user)['items']
    all_tasks = []
    for version in version_items:
        version_id = version['c_schedule_version_id']
        version_tasks = tasks(version_id, db, user)['items']
        all_tasks.extend(version_tasks)
    return {
        'versions': version_items,
        'tasks': all_tasks,
        'versionCount': len(version_items),
        'taskCount': len(all_tasks),
        'generatedAt': datetime.now(timezone.utc).isoformat(),
    }

@router.get('/schedule-versions/{version_id}/tasks')
def tasks(version_id: str, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    """Return saved tasks with current production-order details."""
    rows=db.execute(text('''select t.*,mes.c_status as c_mes_dispatch_status,mes.c_first_batch_id as c_mes_first_batch_id,
        o.c_order_no,o.c_product_id,product.c_product_name,o.c_route_id,o.c_route_code,o.c_sales_order_no,o.c_customer_id,
        coalesce(cu.c_customer_name,o.c_customer_id) as c_customer_name,o.d_customer_due_time,
        o.c_specification,o.n_order_quantity,o.c_material_ready_status,op.n_sequence_no,p.c_process_name,p.c_process_code,
        p.n_standard_duration,p.c_duration_unit,p.j_process_constraints,resource.c_resource_code,resource.c_resource_name,
        coalesce(nullif(t.j_schedule_details->>'workshopCode',''),resource.c_workshop_code) as c_workshop_code,
        resource.b_enabled as resource_enabled,
        route_path.c_route_process_path
        from t_aps_task_schedule_task t
        left join t_int_mes_dispatch_task mes on mes.c_schedule_version_id=t.c_schedule_version_id and mes.c_task_id=t.c_task_id
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join lateral (
            select nullif(trim(p.c_product_name),'') as c_product_name
            from t_mst_product_product p
            where p.c_product_id=o.c_product_id or p.c_product_code=o.c_product_id
            order by (p.c_product_id=o.c_product_id) desc,p.b_enabled desc,p.d_source_update_time desc nulls last,p.n_record_seq desc
            limit 1
        ) product on true
        left join t_mst_customer_customer cu on cu.c_customer_id=o.c_customer_id or cu.c_customer_code=o.c_customer_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join t_res_base_resource resource on resource.c_resource_id=t.c_resource_id
        left join lateral (select coalesce(nullif(t.j_schedule_details->>'routePath',''), (
            select string_agg(coalesce(p2.c_process_name,p2.c_process_code), ' → ' order by op2.n_sequence_no)
            from t_ord_route_order_process op2 join t_mst_route_process p2 on p2.c_process_id=op2.c_process_id
            where op2.c_order_id=o.c_order_id and exists (select 1 from t_aps_task_schedule_task chain_task
                where chain_task.c_order_process_id=op2.c_order_process_id and chain_task.c_schedule_version_id=t.c_schedule_version_id)
        )) as c_route_process_path) route_path on true
        where t.c_schedule_version_id=:id order by t.c_resource_id,t.d_plan_start_time'''),{'id':version_id}).mappings().all()
    items=[dict(row) for row in rows]
    blocks = dispatch_blocks(db, items)
    saved = {r['c_task_id']:valid_schedule_details(r) for r in items}
    tool_minutes = {}
    tool_ids = {i for d in saved.values() for i in d.get('toolInstanceIds', [])}
    default_tool_changeover_minutes(db, tool_ids, tool_minutes)
    transition_lookup = TransitionLookup(db) if items else None
    binding_codes = {r['c_process_code'] for r in items if r.get('c_process_code')}
    bindings_by_process = device_bindings(db,binding_codes)
    changeovers_by_process = {code:device_changeovers(bindings) for code,bindings in bindings_by_process.items()}
    def operation(row):
        details=saved[row['c_task_id']]
        timing,_ = process_policy(None, row['c_process_name'], row['c_process_code'],
                                  {**(row['j_process_constraints'] or {}), **(details.get('routeTiming') or {})})
        return {'product_id':row['c_product_id'],'process_code':row['c_process_code'],'process_name':row['c_process_name'],
                'constraints':timing,'selectedToolInstances':details.get('toolInstanceIds',[])}

    previous={}
    for item in items:
        if item['c_task_id'] in blocks:
            item['mesBlockReason'] = blocks[item['c_task_id']]
        elif item['resource_enabled'] is False and item['c_task_status'] in ('planned','ready'):
            item['mesBlockReason'] = '原设备已停用，请重新安排设备'
        predecessor=previous.get(item['c_resource_id'])
        details=saved[item['c_task_id']]
        if details.get('processingMode') != 'outsource' and item['c_resource_code']:
            selected_tools = details.get('toolInstanceIds', [])
            target = operation(item)
            device_changeovers_by_code = changeovers_by_process.get(item['c_process_code'], {})
            placed = {**target,'reprepare_tooling':True,'resource_changeover_minutes':device_changeovers_by_code}
            prior = operation(predecessor) if predecessor else {}
            replan_minutes,_ = resolve_transition_minutes(db, prior, placed,
                item['c_resource_code'],tool_changeovers=tool_minutes,lookup=transition_lookup)
            opening_minutes,_ = resolve_transition_minutes(db, prior, placed,
                item['c_resource_code'],tool_changeovers=tool_minutes,lookup=transition_lookup,opening=True)
            item['replanPreparation'] = {
                'toolMinutes':max((tool_minutes[i] for i in selected_tools), default=0),
                'hasTooling':bool(selected_tools),
                'processMinutes':target['constraints'].get('processPrepMinutes',target['constraints'].get('setupMinutes')),
                'originalResource':item['c_resource_code'],
                'equipmentChangeovers':device_changeovers_by_code,
                'originalPredecessor':predecessor['c_task_id'] if predecessor else None,
                'sameSequenceMinutes':replan_minutes,
                'sameSequenceOpeningMinutes':opening_minutes,
            }
        item['n_setup_minutes']=details.get('setupMinutes',0)
        item['n_processing_minutes']=details.get('processingMinutes')
        item['d_setup_start_time']=details.get('setupStart')
        item['j_work_segments']=details.get('workSegments',[])
        if details.get('processingMode') == 'outsource':
            item['processingMode'] = 'outsource'
            continue
        if predecessor:
            if not details:
                item['n_setup_minutes'],_ = resolve_transition_minutes(
                    db,operation(predecessor),operation(item),item['c_resource_code'],
                    tool_changeovers=tool_minutes,lookup=transition_lookup)
            item['c_setup_predecessor_task_id']=predecessor['c_task_id']
        if item['n_setup_minutes']:
            if details.get('toolingReprepared'):
                item['c_setup_reason']='重排工装准备'
            elif not predecessor:
                item['c_setup_reason']='首次准备'
            elif predecessor.get('c_product_id')!=item.get('c_product_id'):
                item['c_setup_reason']='产品切换调试'
            elif predecessor.get('c_process_code')!=item.get('c_process_code'):
                item['c_setup_reason']='工艺切换调试'
            else:
                item['c_setup_reason']='更换工装'
        previous[item['c_resource_id']]=item
    return {'items':items}

@router.post('/schedule-versions/{version_id}/adopt')
def adopt(version_id: str, body: AdoptRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_ADOPT'))):
    lock_adoption_state(db)
    # 基线对比与正式版本切换处于同一个受保护事务。
    row=db.execute(text("select c_schedule_status,n_expected_version,j_adoption_baseline from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='candidate' for update"),{'id':version_id}).mappings().first()
    if not row: raise HTTPException(409,detail={'code':'VERSION_NOT_CANDIDATE','message':'候选版本不存在或已处理'})
    if int(body.expected_version) != int(row['n_expected_version']): raise HTTPException(409,detail={'code':'VERSION_CONFLICT','message':'排产版本已被其他用户更新，请刷新后重试'})
    require_current_baseline(db, row['j_adoption_baseline'])
    task_count=db.execute(text('select count(*) from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':version_id}).scalar_one()
    if int(task_count or 0) <= 0:
        raise HTTPException(409,detail={'code':'VERSION_EMPTY','message':'候选版本没有可执行任务，不能采纳为空的正式排产版本'})
    validation=validate_version(db,version_id)
    if not validation['valid']:
        raise HTTPException(409,detail={'code':'CANDIDATE_CONSTRAINT_VIOLATION',
            'message':'候选版本不满足当前生产硬约束，请调整或重新预排','conflicts':validation['errors']})
    for task_id,details in validation['details'].items():
        db.execute(text('update t_aps_task_schedule_task set j_schedule_details=cast(:details as jsonb) where c_task_id=:task and c_schedule_version_id=:version'),
            {'task':task_id,'version':version_id,'details':json.dumps(details)})
    db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' for update")).all()
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    updated=db.execute(text("update t_aps_version_schedule_version set c_schedule_status='formal',d_adopted_time=now(),d_update_time=now(),n_expected_version=n_expected_version+1 where c_schedule_version_id=:id and c_schedule_status='candidate' and n_expected_version=:expected"),{'id':version_id,'expected':body.expected_version})
    if updated.rowcount != 1: raise HTTPException(409,detail={'code':'VERSION_CONFLICT','message':'排产版本已被其他用户更新，请刷新后重试'})
    db.execute(text("update t_ord_base_production_order set c_order_status='scheduled',d_update_time=now() where c_order_status not in ('dispatched','partially_dispatched','running','completed','cancelled') and c_order_id in (select distinct c_order_id from t_aps_task_schedule_task where c_schedule_version_id=:id)"),{'id':version_id})
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'SCHEDULE_ADOPT','schedule_version',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':version_id,'after':json.dumps({'status':'formal'})})
    db.commit(); return {'scheduleVersionId':version_id,'status':'formal'}

@router.get('/rolling-automation')
def rolling_automation(user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    return automation_schedule()


@router.post('/rolling-versions')
def rolling(body: RollingRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    return create_rolling_version(body, db, user)


def create_rolling_version(body, db, user, *, report_cutoff=None):
    lock_plan_writer(db)
    adoption_baseline=current_adoption_baseline(db)
    source=db.execute(text("select c_rule_version_id,c_data_baseline_id,c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id"),{'id':body.schedule_version_id}).mappings().first()
    if not source: raise HTTPException(404,detail={'code':'VERSION_NOT_FOUND','message':'排产版本不存在'})
    current_formal=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if source['c_schedule_status'] != 'formal' or current_formal != body.schedule_version_id: raise HTTPException(409,detail={'code':'ROLLING_SOURCE_NOT_FORMAL','message':'滚动计划只能基于当前正式排产版本生成'})
    progress_sql = REPORT_PROGRESS_SQL
    extra_progress = ''
    params = {'version': body.schedule_version_id}
    if report_cutoff is not None:
        params['report_cutoff'] = report_cutoff
        extra_progress = ', progress.has_late_report, progress.has_mes_report'
        # Inspect the complete event set. A late event may already have changed
        # task state, so defer that order instead of rescheduling stale quantities.
        progress_sql = progress_sql.replace('from t_mes_actual_execution e', """
            , coalesce(bool_or(e.d_event_time > :report_cutoff
                               or e.d_create_time > :report_cutoff), false) as has_late_report
            , coalesce(bool_or(e.n_report_quantity > 0 and
                coalesce(e.j_event_data->>'source','') <> 'aps-quantity-report'), false) as has_mes_report
            from t_mes_actual_execution e""")
    all_rows=db.execute(text(f'''select t.*,o.n_order_quantity,o.c_order_status as _order_status,o.b_source_excluded as _source_excluded,o.c_customer_id,o.c_customer_grade_snapshot,o.b_urgent,o.c_product_id,o.c_specification,o.d_customer_due_time,o.d_expected_arrival_time,p.c_process_code,p.c_process_name,p.n_standard_duration,p.j_process_constraints as _constraints,op.n_sequence_no,op.n_planned_quantity,
        progress.actual_quantity,progress.report_event_count,progress.explicit_completion,progress.last_production_report_at,
        case when t.c_task_status='completed' then progress.last_production_report_at end as _actual_completion_at{extra_progress}
        from t_aps_task_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        cross join lateral ({progress_sql}) progress
        where t.c_schedule_version_id=:version order by t.d_plan_start_time'''),params).mappings().all()
    all_rows=[dict(row) for row in all_rows]
    excluded_requested = [row['c_task_id'] for row in all_rows if row['c_task_id'] in (body.task_ids or []) and below_minimum_order_quantity(row['n_order_quantity'])]
    if excluded_requested:
        raise HTTPException(422, detail={'code':'ORDER_QUANTITY_BELOW_MINIMUM','message':'订单数量小于500，不参与滚动重排','taskIds':excluded_requested})
    # 显式选择任务时自动纳入同订单的未执行工艺链；保护任务永远只进入继承占用。
    # 已下发 MES 的任务本身属于执行保护边界；只有 MES 已回传部分完成量时，
    # 才允许把剩余量作为新的滚动任务重排，原任务仍保留在正式版本占用中。
    requested = set(body.task_ids or [])
    if report_cutoff is not None:
        late_orders = {row['c_order_id'] for row in all_rows if row['has_late_report']}
        requested = {
            row['c_task_id'] for row in all_rows
            if row['c_order_id'] not in late_orders and row['has_mes_report']
            and not row['_source_excluded'] and row['_order_status'] != 'source_excluded'
            and not below_minimum_order_quantity(row['n_order_quantity'])
            and can_split_reported(row)
        }
        if not requested:
            return {'status': 'skipped', 'reason': 'NO_ELIGIBLE_MES_REMAINDER'}
    split_ids = {row['c_task_id'] for row in all_rows if row['c_task_id'] in requested and can_split_reported(row)}
    selected_ids, selected_orders, missing, blocked = rolling_task_selection(all_rows, requested or None, split_ids)
    if missing:
        raise HTTPException(404, detail={'code':'ROLLING_TASK_NOT_FOUND','message':'滚动任务不存在','taskIds':missing})
    if blocked:
        raise HTTPException(409, detail={'code':'ROLLING_TASK_FROZEN','message':'已执行、已下发或冻结任务不能作为滚动重排对象','taskIds':blocked})
    vid=new_id('roll'); no='ROLL-'+vid[-8:]
    db.execute(text("insert into t_aps_version_schedule_version (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values (:id,:no,'rolling','candidate',:rule,:base,:by)"),{'id':vid,'no':no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'by':user['sub']})
    save_adoption_baseline(db, vid, adoption_baseline)
    rows=[dict(row) for row in all_rows if row['c_task_id'] in selected_ids]
    previous = {}
    for row in sorted(all_rows, key=lambda r:(r['d_plan_start_time'],r['c_task_id'])):
        rid = row['c_resource_id']
        row['_original_predecessor_task_id'] = previous.get(rid)
        previous[rid] = row['c_task_id']
    inherited_rows = [row for row in all_rows if row['c_task_id'] not in selected_ids]
    prefixes = {row['c_task_id']:reported_prefix(row) for row in rows if row['c_task_id'] in split_ids}
    inherited_rows.extend(prefixes.values())
    policies = load_order_policies(db, selected_orders)
    bindings = device_bindings(db, {row['c_process_code'] for row in rows})
    rolling_rows = []
    completed_rows = []
    inserted_count = inherited_count = 0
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
        constraints, fact = process_policy(policies.get(order_id), row['c_process_name'],
                                           row['c_process_code'], row.get('_constraints'), saved)
        standard = saved.get('routeStandardMinutes', row['n_standard_duration'])
        row['_route_snapshot'] = route_snapshot(policies.get(order_id), constraints, standard, saved.get('routePath'))
        release = returned_by_order.get(order_id)
        if release and (not row.get('d_expected_arrival_time') or release > row['d_expected_arrival_time']):
            row['d_expected_arrival_time'] = release
        remaining = remaining_to_schedule(row['n_plan_quantity'], row['actual_quantity'], row['report_event_count'],
                                          row['c_task_status']=='completed')
        if not remaining:
            completed_rows.append({**row, '_actual_completion_at':row.get('last_production_report_at') or row.get('_actual_completion_at')})
            continue
        if fact:
            key = (order_id,row['c_order_process_id'])
            quantity = min(remaining, commitment_left.get(key, fact['quantity']))
            commitment_left[key] = commitment_left.get(key, fact['quantity']) - quantity
            fact = {**fact, 'quantity':quantity}
        parts = committed_parts(remaining, constraints, fact)
        if fact and fact['status'] in RECEIVED and fact['returnedAt']:
            returned_by_order[order_id] = max(fact['returnedAt'], release) if release else fact['returnedAt']
        for index,(quantity,part_constraints) in enumerate(parts):
            part = dict(row)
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
            if not duration and times:
                part_constraints = {**part_constraints, 'taktResources':list(times)}
            if not duration and not times:
                old = valid_schedule_details(row)
                previous_minutes = old.get('processingMinutes') if old.get('processingMode') != 'outsource' else None
                if previous_minutes:
                    duration = ceil(previous_minutes * quantity / float(row['n_plan_quantity']))
                elif row['c_resource_id'] and not old and not outside_allowed(part_constraints):
                    from app.scheduling.unified_model import working_minute, working_windows
                    span = max(1, ceil((row['d_plan_end_time']-row['d_plan_start_time']).total_seconds()/60))
                    resource = db.execute(text('select * from t_res_base_resource where c_resource_id=:id'),{'id':row['c_resource_id']}).mappings().first()
                    if resource:
                        calendar = ConstraintService(db,row['d_plan_start_time'],span)
                        duration = ceil(working_minute(working_windows(calendar.calendar_blocks(resource),span),span)
                                        * quantity / float(row['n_plan_quantity']))
                if not duration:
                    part_constraints = {**part_constraints, 'inhouseUnavailable': True}
            part.update(_constraints=part_constraints, _remaining=quantity,
                        _duration=timedelta(minutes=max(1,duration or min(times.values(),default=1))),
                        _device_durations=times,_device_setups=setups,
                        _device_changeovers=device_changeovers(process_bindings))
            rolling_rows.append(part)
    solved = _solve_rolling_cp_sat(db,rolling_rows,[*inherited_rows,*completed_rows],datetime.now(timezone.utc).replace(second=0,microsecond=0))
    completed_ids = {row['c_task_id'] for row in completed_rows}
    for row in [*inherited_rows,*completed_rows]:
        complete = row['c_task_id'] in completed_ids
        db.execute(text("""insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            values (:task,:ver,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,:expected,cast(:details as jsonb))"""),
            {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':row['c_resource_id'],
             'start':row['d_plan_start_time'],'end':row['d_plan_end_time'],'qty':row['n_plan_quantity'],
             'status':'completed' if complete else row['c_task_status'], 'reason':row['c_freeze_reason'],
             'frozen':complete or row['b_frozen'],'expected':row.get('n_expected_version') or 1,'details':json.dumps(inherited_details(row))})
        if complete: inserted_count+=1
        else: inherited_count+=1
    for row,resource,start,end in solved:
        db.execute(text("""insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,j_schedule_details)
            values (:task,:ver,:order,:process,:resource,:start,:end,:qty,'planned',:reason,false,cast(:details as jsonb))"""),
            {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':resource,
             'start':start,'end':end,'qty':row['_remaining'],'reason':None,'details':json.dumps({**schedule_details(row['_solved']),
                 **({'rollingSplit':row['_rolling_split']} if row.get('_rolling_split') else {})})})
        inserted_count+=1
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'ROLLING_CREATE','schedule_version',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':vid,'after':json.dumps({'sourceVersionId':body.schedule_version_id,'taskCount':inserted_count,'inheritedTaskCount':inherited_count})})
    db.commit(); return {'scheduleVersionId':vid,'scheduleVersionNo':no,'status':'candidate','taskCount':inserted_count,'inheritedTaskCount':inherited_count}

@router.post('/schedule-versions/compare')
def compare_versions(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    ids=payload.get('versionIds') or payload.get('version_ids') or []
    if len(ids)<2: raise HTTPException(422,detail={'code':'COMPARE_REQUIRES_TWO','message':'至少选择两个排产版本'})
    rows=db.execute(text("select c_schedule_version_id,c_schedule_version_no,c_schedule_status,c_schedule_version_type,c_rule_version_id,c_data_baseline_id,d_create_time from t_aps_version_schedule_version where c_schedule_version_id = any(:ids)"),{'ids':ids}).mappings().all()
    summaries=[]
    for row in rows:
        metrics=db.execute(text("select count(*) as task_count,count(*) filter (where d_plan_end_time>o.d_customer_due_time) as late_count,max(d_plan_end_time) as latest_end from t_aps_task_schedule_task t left join t_ord_base_production_order o on o.c_order_id=t.c_order_id where t.c_schedule_version_id=:id"),{'id':row['c_schedule_version_id']}).mappings().one()
        summaries.append({**dict(row),**dict(metrics)})
    return {'items':summaries,'differences':{'versions':len(rows)}}

@router.get('/rolling-comparison')
def rolling_comparison(version_id: str | None = None, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    current=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if version_id and version_id != current: raise HTTPException(409, detail={'code':'VERSION_NOT_CURRENT_FORMAL','message':'只能查询当前正式版本的滚动对比'})
    version=version_id or current
    if not version: return {'versionId':None,'items':[]}
    rows=db.execute(text(f'''select t.b_frozen,t.c_freeze_reason,t.j_schedule_details,t.c_task_id,t.c_order_id,t.c_order_process_id,t.c_resource_id,t.n_plan_quantity,t.d_plan_start_time,t.d_plan_end_time,t.c_task_status,
        o.c_order_no,o.c_product_id,o.c_route_id,o.c_route_code,p.c_process_name,p.c_process_code,o.d_customer_due_time,
        route_path.c_route_process_path,
        progress.actual_quantity,progress.report_event_count,progress.explicit_completion
        from t_aps_task_schedule_task t
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral (select coalesce(nullif(t.j_schedule_details->>'routePath',''), (
            select string_agg(coalesce(p2.c_process_name,p2.c_process_code), ' → ' order by op2.n_sequence_no)
            from t_ord_route_order_process op2 join t_mst_route_process p2 on p2.c_process_id=op2.c_process_id
            where op2.c_order_id=o.c_order_id and exists (select 1 from t_aps_task_schedule_task chain_task
                where chain_task.c_order_process_id=op2.c_order_process_id and chain_task.c_schedule_version_id=t.c_schedule_version_id)
        )) as c_route_process_path) route_path on true
        cross join lateral ({REPORT_PROGRESS_SQL}) progress
        where t.c_schedule_version_id=:version
        order by t.d_plan_start_time'''),{'version':version}).mappings().all()
    items=[]
    for row in rows:
        item=dict(row)
        item['has_report']=bool(item['report_event_count'])
        item['can_roll_reported'] = can_split_reported(item)
        item.pop('j_schedule_details')
        explicit_completion = item.pop('explicit_completion')
        reason = None
        if item['c_task_status'] != 'cancelled':
            reason = report_completion_reason(item['n_plan_quantity'], item['actual_quantity'], item['has_report'])
        item['completed_by_tolerance'] = reason == TOLERANCE_COMPLETION_REASON and not explicit_completion
        if reason:
            item['c_task_status']='completed'
        item['rolling_quantity']=remaining_to_schedule(item['n_plan_quantity'],item['actual_quantity'],item['has_report'],item['c_task_status'] in ('completed','cancelled'))
        items.append(item)
    return {'versionId':version,'completionTolerance':float(COMPLETION_TOLERANCE),'items':items,'totalPlanQuantity':sum((x['n_plan_quantity'] or 0) for x in items),'totalActualQuantity':sum((x['actual_quantity'] or 0) for x in items),'totalRollingQuantity':sum(x['rolling_quantity'] for x in items)}
