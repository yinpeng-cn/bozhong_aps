from app.services.schedule_rules import scheduling_rule, grade_order
from app.services.schedule_visibility import visible_tasks
from app.services.dispatch_boundary import DISPATCH_FACT, PENDING_SCHEDULE, can_change_plan_status, is_plan_paused
from app.services.order_quantity import below_minimum_order_quantity
from app.services.execution_completion import (
    COMPLETION_TOLERANCE, TOLERANCE_COMPLETION_REASON, REPORT_PROGRESS_SQL,
    remaining_to_schedule,
)
from app.services.workshop_binding import process_workshops
from collections import Counter
from datetime import datetime, timezone, timedelta
from typing import Annotated
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.config.automation import automation_schedule
from app.schemas.api import ScheduleRunRequest, AdoptRequest, RollingRequest, RollingReplanRequest
from app.api.orders import _order_scope_allowed
from app.api.pagination import PublicPage
from app.security import get_current_user, require_permission
from app.scheduling.engine import run_schedule
from app.scheduling.outsource_inputs import route_snapshot, effective_order_steps, load_order_policies, outside_allowed, process_policy, committed_parts, device_bindings, device_changeovers, device_times, RECEIVED, dispatch_blocks
from app.services.duration import duration_for_quantity
from app.services.ids import new_id
from app.services.adoption_baseline import current_adoption_baseline, save_adoption_baseline, lock_adoption_state, require_current_baseline, lock_plan_writer
from app.services.sync_transaction import DeferredCommitSession
from app.services.customer_grade import current_customer_grade
from app.scheduling.work_details import schedule_details, valid_schedule_details
from app.scheduling.constraint_model import ConstraintService, resolve_transition_minutes
from app.scheduling.configuration_diagnostics import ConfigurationDiagnostics, missing_route_issue, process_target
from app.scheduling.outsource_capacity import assess_outsource
from app.scheduling.transition_lookup import TransitionLookup
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import UnifiedCPSATSolver
import json
from hashlib import sha256
from math import ceil
from app.scheduling.version_validation import validate_version
from app.scheduling.occupancy import occupies_plan_capacity
from app.scheduling.rolling_progress import can_split_reported, inherited_details, reported_prefix, split_tag

ROLLING_PROTECTED_STATUSES = frozenset({'completed', 'cancelled', 'in_progress', 'running', 'dispatched', 'paused'})


def _rolling_order_eligible(row):
    state = row.get('_order_status', row.get('c_order_status'))
    return (state not in ('completed', 'cancelled', 'source_excluded') and not row.get('_source_excluded')
            and not below_minimum_order_quantity(row.get('n_order_quantity')))


def _unstarted_rolling_task(row):
    return (row['c_task_status'] not in ROLLING_PROTECTED_STATUSES and not row.get('b_frozen')
            and not row.get('report_event_count') and not row.get('dispatch_status'))


def _rolling_remaining(row):
    return remaining_to_schedule(row['n_plan_quantity'], row.get('actual_quantity'), row.get('report_event_count'),
                                 row['c_task_status'] in ('completed', 'cancelled'))


def _default_rolling_tasks(rows):
    movable, partial = set(), set()
    for row in rows:
        if not _rolling_order_eligible(row) or row['c_task_status'] == 'paused':
            continue
        task_id = row['c_task_id']
        if can_split_reported(row):
            movable.add(task_id)
            partial.add(task_id)
        elif _unstarted_rolling_task(row) and can_change_plan_status(row) and _rolling_remaining(row) > 0:
            movable.add(task_id)
    return movable, partial


def _paused_predecessors(rows, selected_rows):
    last_stage = {}
    for row in selected_rows:
        sequence = row.get('n_sequence_no')
        if sequence is not None:
            order = row['c_order_id']
            last_stage[order] = max(last_stage.get(order, sequence), sequence)
    predecessors = [row for row in rows if row['c_task_status'] == 'paused'
                    and row.get('n_sequence_no') is not None and row['c_order_id'] in last_stage
                    and row['n_sequence_no'] < last_stage[row['c_order_id']]]
    return sorted(predecessors, key=lambda row: (row.get('c_order_no') or row['c_order_id'], row['c_order_id'],
                                                 row['n_sequence_no'], row['c_task_id']))


def _rolling_order_groups(selected_rows, paused_rows, visible_ids):
    rows = [row for row in selected_rows if row['c_task_id'] in visible_ids]
    active_order_ids = {row['c_order_id'] for row in rows}
    rows.extend(row for row in paused_rows if row['c_order_id'] in active_order_ids and row['c_task_id'] in visible_ids)
    groups = {}
    for row in sorted(rows, key=lambda row: (row['c_order_no'] or row['c_order_id'], row['c_product_id'] or '',
                                             row['c_order_line_no'] or '', row['c_order_id'],
                                             row['n_sequence_no'] or 0, row['c_task_id'])):
        order_no = row['c_order_no'] or row['c_order_id']
        groups.setdefault(order_no, {'orderNo':order_no, 'tasks':[]})['tasks'].append({
            'taskId':row['c_task_id'], 'processName':row['c_process_name'] or row['c_process_code'],
            'productId':row['c_product_id'], 'orderLineNo':row['c_order_line_no'],
            'sequence':row['n_sequence_no'], 'status':row['c_task_status'],
            'remainingQuantity':_rolling_remaining(row),
        })
    return list(groups.values())


def rolling_task_selection(all_rows, requested_task_ids=None, allow_dispatched_ids=None):
    """Return movable rolling tasks while keeping protected work inherited."""
    rows = [dict(row) for row in all_rows]
    by_id = {str(row['c_task_id']): row for row in rows}
    requested = None if requested_task_ids is None else {str(task_id) for task_id in requested_task_ids}
    requested_rows = [by_id[i] for i in (requested or ()) if i in by_id]
    paused_orders = {row['c_order_id'] for row in rows if is_plan_paused(row)}
    split_ids = set(allow_dispatched_ids or ()) & (requested or set())
    def movable(row):
        return _rolling_order_eligible(row) and row['c_order_id'] not in paused_orders and (
            (str(row['c_task_id']) in split_ids and can_split_reported(row)) or _unstarted_rolling_task(row))
    missing = sorted(requested - set(by_id)) if requested is not None else []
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


def _rolling_write_scope(db, user_id, task_ids):
    eligible = set(task_ids)
    for permission in ('SCHEDULE_RUN', 'SCHEDULE_ADOPT'):
        if not eligible:
            break
        cte, scope, restricted = visible_tasks(db, user_id, effective_only=True, permission_code=permission, action='write')
        if restricted:
            eligible = set(db.execute(text(cte + ' select c_task_id from visible_tasks where c_task_id=any(:ids)'),
                                      {**scope,'ids':sorted(eligible)}).scalars())
    return eligible


def _solve_rolling_unified(db, rows, inherited_rows, started, rule):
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
    fixed_rows=[dict(row) for row in inherited_rows if occupies_plan_capacity(row)]
    original_chains={}
    for row in [*rows,*fixed_rows]:
        if row['c_resource_id'] and row['d_plan_start_time']:
            original_chains.setdefault(row['c_resource_id'],[]).append(row)
    previous_by_task={}
    for chain in original_chains.values():
        previous=None
        for row in sorted(chain,key=lambda r:(r['d_plan_start_time'],r['c_task_id'])):
            previous_by_task[row['c_task_id']]=previous
            previous=row['c_task_id']
    for row in fixed_rows:
        row.setdefault('_original_predecessor_task_id', previous_by_task.get(row['c_task_id']))
    snapshot=build_planning_snapshot(
        process_workshops=process_workshops(db),
        data_baseline_id='rolling-runtime', rule_version_id=rule['c_rule_version_id'],
        tasks=tasks, resources=resources,
        formal_occupancy=fixed_rows, allow_empty=True,
    )
    release_minutes=max([0]+[max(0,(task['earliest_start']-started).total_seconds()/60) for task in tasks if task.get('earliest_start')])
    planning_minutes=sum(task['duration_minutes'] for task in tasks)
    selected_orders={task['order_id'] for task in tasks}
    inherited_release=max([0]+[max(0,(row['d_plan_end_time']-started).total_seconds()/60)
        for row in fixed_rows if row['c_order_id'] in selected_orders])
    horizon=max(14*1440,planning_minutes*4)+ceil(max(release_minutes,inherited_release))+1
    result=UnifiedCPSATSolver(db, started, horizon, max_time_seconds=30, workers=8, grade_order=grade_order(rule['j_rule_snapshot'])).solve(snapshot, scenario_policy('rolling'))
    if result.status not in ('optimal', 'feasible', 'timeout_with_solution'):
        sources = {str(row['c_task_id']): row for row in rows}
        conflicts = []
        for conflict in result.conflicts:
            source = sources.get(conflict.get('taskId'))
            if source:
                conflict = {**conflict, 'orderId':source['c_order_id'], 'orderNo':source.get('c_order_no'),
                            'processName':source.get('c_process_name')}
            conflicts.append(conflict)
        tooling_conflict=next((conflict for conflict in conflicts
                               if conflict.get('code') in ('TOOLING_UNAVAILABLE','FORMAL_TOOLING_FACTS_MISSING')), None)
        raise HTTPException(409, detail={
            'code':'ROLLING_INFEASIBLE',
            'message':tooling_conflict['message'] if tooling_conflict else '滚动排程在班次、停机、设备或工装约束下无可行解',
            'solverStatus':result.status,
            'conflicts':conflicts,
        })
    by_id={item['task_id']: item for item in result.tasks}
    for row in inherited_rows:
        if tooling := result.inherited_tooling.get(row['c_task_id']):
            row['j_schedule_details'] = {**(row.get('j_schedule_details') or {}), **tooling}
    for row in rows:
        row['_solved'] = by_id[row['c_task_id']]
    return [(row, by_id[row['c_task_id']]['resource_id'], by_id[row['c_task_id']]['start'], by_id[row['c_task_id']]['end']) for row in rows]

def _solve_rolling_cp_sat(db, rows, inherited_rows, started, rule):
    """Compatibility name for the single shared rolling solver entry point."""
    return _solve_rolling_unified(db, rows, inherited_rows, started, rule)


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

    orders = db.execute(text("""select c_order_id,c_order_no,c_customer_id,c_route_id,c_route_code,c_product_id,c_specification,
            n_order_quantity,c_material_ready_status,b_locked,c_order_status,b_source_excluded,j_route_snapshot->>'erpBusinessStatus' as erp_status
        from t_ord_base_production_order where c_order_id=any(:ids)"""), {'ids':requested}).mappings()
    visible = {row['c_order_id']: row for row in orders
               if _order_scope_allowed(db, user['sub'], row, permission_code='SCHEDULE_RUN')}
    released = {oid for oid, row in visible.items() if row['erp_status'] in ('已完工','完工','结案','结算')}
    policy_ids = [oid for oid in visible if oid not in released]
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
        if order_id in released:
            continue
        order = visible.get(order_id)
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
            issue = missing_route_issue(policy.get('route'), order['c_product_id'])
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

    for item in items:
        if item.get('reasonCode'):
            continue
        issues = item['configIssues']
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
    return {'ready': not blocked and not released, 'selectionChanged':bool(released), 'items': items, 'blocked': blocked,
            'formalToolingIssues': [], 'remainingOrderIds':[i['orderId'] for i in items if i.get('reasonCode') not in ('ORDER_NOT_FOUND','ORDER_STATE_BLOCKED')]}

@router.post('/schedule-runs')
def schedule(body: ScheduleRunRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    return run_schedule(db,body.order_ids,body.rule_version_id,body.algorithm_mode,user['sub'],
                        pending_only=body.pending_only,source_version_id=body.source_version_id)

@router.get('/schedule-versions')
def versions(
    db: Session=Depends(get_db),
    user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read')),
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    history: bool = False,
):
    return {'items': _version_items(db, user, limit=limit, history=history)}


def _version_items(db, user, *, limit=None, history=False, version_ids=None):
    # Return the run snapshot and persisted task counts with every version.
    # The old response exposed only the version header; after a page refresh
    # the front end had no durable initial order snapshot and rendered
    # “初始快照未找到 / 0 单”, even though the candidate had been solved.
    cte, params, restricted = visible_tasks(db, user['sub'], current_formal=not history)
    rows=db.execute(text(cte + ''' select v.c_schedule_version_id,v.c_schedule_version_no,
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
            from (select distinct c_order_id from visible_tasks
                  where c_schedule_version_id=v.c_schedule_version_id) related
            left join t_ord_base_production_order o on o.c_order_id=related.c_order_id
        ),'[]'::jsonb) end as j_record_orders
        from (select * from t_aps_version_schedule_version header
              where (:all_versions or header.c_schedule_version_id=any(:version_ids))
                and (not :restricted or exists(select 1 from visible_tasks vt where vt.c_schedule_version_id=header.c_schedule_version_id))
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
            from visible_tasks t
            left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
            left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where t.c_schedule_version_id=v.c_schedule_version_id
        ) metrics on true
        order by v.d_create_time desc, v.c_schedule_version_id desc'''),
        {**params, 'restricted':restricted, 'limit': limit, 'include_order_refs': limit is not None,
         'all_versions': version_ids is None, 'version_ids': version_ids or []}).mappings().all()
    items = [dict(row) for row in rows]
    if restricted:
        for item in items:
            item.update(j_input_summary=None, j_output_summary=None, j_conflict_summary=None,
                        b_legacy_snapshot_missing=False, scopeFiltered=True)
    return items


@router.get('/schedule-results', summary='分页查询排产任务及其版本')
def schedule_results(paging: PublicPage = Depends(), db: Session = Depends(get_db),
                     user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    cte, params, _ = visible_tasks(db, user['sub'], current_formal=True)
    predicate, search = paging.sql_filter(
        'v.c_schedule_version_id', 'v.c_schedule_version_no', 'v.c_schedule_version_type',
        'v.c_schedule_status', 't.c_task_id', 't.c_order_id', 'o.c_order_no', 'o.c_sales_order_no',
        'o.c_product_id', 'r.c_resource_code', 'r.c_resource_name', 'p.c_process_code', 'p.c_process_name',
        "coalesce(nullif(t.j_schedule_details->>'workshopCode',''),r.c_workshop_code)")
    search_joins = """left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_res_base_resource r on r.c_resource_id=t.c_resource_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id""" if search else ''
    query = cte + f""", matches as (
        select t.c_task_id,t.c_schedule_version_id,v.d_create_time,t.c_resource_id,t.d_plan_start_time
        from visible_tasks t join t_aps_version_schedule_version v using(c_schedule_version_id)
        {search_joins} where {predicate}
    ), page as (select * from matches order by d_create_time desc,c_schedule_version_id desc,
        c_resource_id,d_plan_start_time,c_task_id limit :limit offset :offset)
    select totals.*,page.c_task_id,page.c_schedule_version_id
    from (select count(*) as tasks,count(distinct c_schedule_version_id) as versions from matches) totals
        left join page on true
    order by page.d_create_time desc,page.c_schedule_version_id desc,page.c_resource_id,page.d_plan_start_time,page.c_task_id"""
    page = db.execute(text(query), {**params, **search, **paging.bounds()}).mappings().all()
    task_ids = [row['c_task_id'] for row in page if row['c_task_id'] is not None]
    version_ids = list(dict.fromkeys(row['c_schedule_version_id'] for row in page if row['c_schedule_version_id'] is not None))
    version_items = _version_items(db, user, version_ids=version_ids) if version_ids else []
    task_items = _read_task_items(db, cte, params, version_ids, task_ids) if task_ids else []
    by_id = {item['c_task_id']: item for item in task_items}
    return {**paging.metadata(page[0]['tasks']), 'versions': version_items,
            'tasks': [by_id[tid] for tid in task_ids if tid in by_id],
            'versionCount': page[0]['versions'], 'taskCount': page[0]['tasks'],
            'generatedAt': datetime.now(timezone.utc).isoformat()}


@router.get('/schedule-versions/{version_id}/tasks')
def tasks(version_id: str, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read')), history: bool=False, include_elapsed: bool=False, effective_only: bool=False):
    """Return saved tasks with current production-order details."""
    cte, params, _ = visible_tasks(db, user['sub'], current_formal=not history, effective_only=effective_only)
    items = _read_task_items(db, cte, params, [version_id])
    if include_elapsed and not history:
        historic,scope,_=visible_tasks(db,user['sub'])
        segments=db.execute(text(historic+''' select t.c_task_id,o.c_order_no,r.c_resource_code,
              greatest(t.d_plan_start_time,(seg->>'start')::timestamptz) as start,
              least(cut.d_released_at,(seg->>'end')::timestamptz) as "end"
            from visible_tasks t join t_aps_released_task_segment cut using(c_task_id)
            join t_aps_version_schedule_version v using(c_schedule_version_id)
            join t_ord_base_production_order o using(c_order_id) join t_res_base_resource r using(c_resource_id)
            cross join lateral jsonb_array_elements(case when jsonb_array_length(coalesce(t.j_schedule_details->'workSegments','[]'))>0
                then t.j_schedule_details->'workSegments' else jsonb_build_array(jsonb_build_object(
                'start',t.d_plan_start_time,'end',t.d_plan_end_time)) end) seg
            where v.c_schedule_status='formal' and t.c_schedule_version_id=:id and t.c_task_status<>'cancelled'
            and (seg->>'start')::timestamptz<cut.d_released_at'''),{**scope,'id':version_id}).mappings()
        return {'items':items,'elapsedSegments':list(segments)}
    return {'items':items}

def _read_task_items(db, cte, scope, version_ids, task_ids=None):
    params = {**scope, 'version_ids': version_ids}
    task_source = 'visible_tasks'
    if task_ids is not None:
        params['task_ids'] = task_ids
        # Changeover data needs the preceding in-house task, even across a page boundary.
        # Include intervening outsource rows: legacy rows with stale snapshots are treated
        # as in-house by valid_schedule_details. Dispatch also needs prior blocked steps.
        cte += """, ranked as (
            select c_task_id,c_schedule_version_id,c_resource_id,c_order_id,c_task_status,
                j_schedule_details->>'processingMode' as mode,
                row_number() over(partition by c_schedule_version_id,c_resource_id
                    order by d_plan_start_time,c_task_id) as pos
            from visible_tasks where c_schedule_version_id=any(:version_ids)
        ), positions as (
            select ranked.*,max(pos) filter(where mode is distinct from 'outsource') over(
                partition by c_schedule_version_id,c_resource_id order by pos
                rows between unbounded preceding and 1 preceding) as prev_pos from ranked
        ), wanted as (select * from positions where c_task_id=any(:task_ids)),
        context_ids as (
            select r.c_task_id from wanted w join ranked r on r.c_schedule_version_id=w.c_schedule_version_id
                and r.c_resource_id is not distinct from w.c_resource_id and r.pos between coalesce(w.prev_pos,1) and w.pos
            union
            select r.c_task_id from ranked r join wanted w using(c_schedule_version_id,c_order_id)
                where r.mode='outsource' or r.c_task_status in ('paused','pending_schedule')
        ), page_context as (select t.* from visible_tasks t join context_ids using(c_task_id))"""
        task_source = 'page_context'
    rows=db.execute(text(cte + f''' select t.*,mes.c_status as c_mes_dispatch_status,mes.c_first_batch_id as c_mes_first_batch_id,
        o.c_order_status,o.j_route_snapshot->>'erpBusinessStatus' as erp_business_status,o.c_order_no,o.c_product_id,product.c_product_name,o.c_route_id,o.c_route_code,o.c_sales_order_no,o.c_customer_id,
        coalesce(cu.c_customer_name,o.c_customer_id) as c_customer_name,o.d_customer_due_time,
        o.c_specification,o.n_order_quantity,o.c_material_ready_status,op.n_sequence_no,p.c_process_name,p.c_process_code,
        p.n_standard_duration,p.c_duration_unit,p.j_process_constraints,resource.c_resource_code,resource.c_resource_name,
        coalesce(nullif(t.j_schedule_details->>'workshopCode',''),resource.c_workshop_code) as c_workshop_code,
        resource.b_enabled as resource_enabled,
        route_path.c_route_process_path
        from {task_source} t
        left join lateral ({DISPATCH_FACT}) mes on true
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
            where op2.c_order_id=o.c_order_id and exists (select 1 from visible_tasks chain_task
                where chain_task.c_order_process_id=op2.c_order_process_id and chain_task.c_schedule_version_id=t.c_schedule_version_id)
        )) as c_route_process_path) route_path on true
        where t.c_schedule_version_id=any(:version_ids)
        order by t.c_schedule_version_id,t.c_resource_id,t.d_plan_start_time,t.c_task_id'''), params).mappings().all()
    items=[dict(row) for row in rows]
    per_version = {}
    for item in items:
        per_version.setdefault(item['c_schedule_version_id'], []).append(item)
    blocks = {}
    for group in per_version.values():
        blocks.update(dispatch_blocks(db, group))
    saved = {r['c_task_id']:valid_schedule_details(r) for r in items}
    tool_minutes = {}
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
        if item['c_task_status'] == PENDING_SCHEDULE:
            item['mesBlockReason'] = '任务待排产，请生成滚动版本'
        elif item['c_task_id'] in blocks:
            item['mesBlockReason'] = blocks[item['c_task_id']]
        elif item['resource_enabled'] is False and item['c_task_status'] in ('planned','ready'):
            item['mesBlockReason'] = '原设备已停用，请重新安排设备'
        machine=(item['c_schedule_version_id'],item['c_resource_id'])
        predecessor=previous.get(machine)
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
                'toolMinutes':0,
                'hasTooling':False,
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
        previous[machine]=item
    return items


@router.get('/schedule-tasks/{task_id}/reports')
def task_reports(task_id: str, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW',action='read'))):
    cte, params, _ = visible_tasks(db, user['sub'])
    rows = db.execute(text(cte + """ select e.c_event_id,e.c_event_type,e.n_report_quantity,e.d_event_time,
            e.j_event_data->>'source' as source,e.j_event_data->>'goodQuantity' as good_quantity,
            e.j_event_data->>'scrapQuantity' as scrap_quantity from visible_tasks t join t_mes_actual_execution e
            on e.c_task_id=any(array_prepend(t.c_task_id::text,array(select jsonb_array_elements_text(
                coalesce(t.j_schedule_details->'executionSourceTaskIds','[]'::jsonb)))))
            where t.c_task_id=:id and e.c_event_type in ('report','completed','scrap')
            order by e.d_event_time,e.c_event_id"""), {**params,'id':task_id}).mappings()
    return {'items':list(rows)}


def _remaining_rolling_selection(db, user_id, source, requested):
    cte, params, _ = visible_tasks(db, user_id, current_formal=True)
    rows = db.execute(text(cte + f""" select t.*, o.n_order_quantity,
        o.c_order_status as _order_status, o.b_source_excluded as _source_excluded,
        dispatch.c_status as dispatch_status, progress.actual_quantity, progress.report_event_count
        from visible_tasks t join t_aps_version_schedule_version v using(c_schedule_version_id)
        join t_ord_base_production_order o using(c_order_id)
        left join lateral ({DISPATCH_FACT}) dispatch on true
        cross join lateral ({REPORT_PROGRESS_SQL}) progress
        where v.c_schedule_status='formal' and t.c_schedule_version_id=:source
          and t.c_order_id in (select c_order_id from visible_tasks
              where c_schedule_version_id=:source and c_task_id=any(:ids))
    """), {**params, 'source': source, 'ids': requested}).mappings().all()
    movable, _, _, _ = rolling_task_selection(rows, requested, requested)
    orders = {r['c_task_id']: r['c_order_id'] for r in rows}
    tasks = [tid for tid in requested if tid in movable]
    return {'sourceVersionId': source, 'remainingTaskIds': tasks,
            'remainingOrderIds': list(dict.fromkeys(orders[tid] for tid in tasks))}


def _rolling_retry(db, user_id, version_id):
    selection = db.execute(text("""select j_after_data from t_aud_log_operation_log
        where c_business_type='schedule_version' and c_business_id=:id and c_action_code='ROLLING_CREATE'
        order by d_create_time desc limit 1"""), {'id':version_id}).scalar() or {}
    source = selection.get('sourceVersionId')
    if 'taskIds' not in selection or not db.execute(text("""select 1 from t_aps_version_schedule_version
            where c_schedule_version_id=:source and c_schedule_status='formal'"""), {'source':source}).scalar():
        # Older candidates stored counts only. Inherited tasks cannot identify
        # which source tasks the planner actually selected.
        return {'reselectRolling': True}
    return _remaining_rolling_selection(db, user_id, source, selection['taskIds'])


def _adoption_task_impact(current, candidate):
    fields = ('c_order_id', 'c_order_process_id', 'c_resource_id', 'd_plan_start_time',
              'd_plan_end_time', 'n_plan_quantity', 'c_task_status')
    before = Counter(tuple(row[field] for field in fields) for row in current)
    after = Counter(tuple(row[field] for field in fields) for row in candidate)
    inherited = (before & after).total()
    removed_by_process, added_by_process = Counter(), Counter()
    for key, count in (before - after).items():
        removed_by_process[key[:2]] += count
    for key, count in (after - before).items():
        added_by_process[key[:2]] += count
    changed = (removed_by_process & added_by_process).total()
    return {'addedTaskCount': len(candidate) - inherited - changed, 'changedTaskCount': changed,
            'inheritedTaskCount': inherited, 'removedTaskCount': len(current) - inherited - changed}


@router.get('/schedule-versions/{version_id}/adoption-preview')
def adoption_preview(version_id: str, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_ADOPT'))):
    cte, params, restricted = visible_tasks(db, user['sub'], effective_only=True)
    rows = db.execute(text(cte + ''' select v.c_schedule_version_id, v.c_schedule_version_no, v.c_schedule_status,
        v.n_expected_version, t.c_task_id, t.c_order_id, t.c_order_process_id, t.c_resource_id,
        t.d_plan_start_time, t.d_plan_end_time, t.n_plan_quantity, t.c_task_status
        from t_aps_version_schedule_version v
        left join visible_tasks t using(c_schedule_version_id)
        where v.c_schedule_version_id=:version or v.c_schedule_version_id=(
            select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal'
            order by d_adopted_time desc nulls last limit 1)'''), {**params, 'version': version_id}).mappings().all()
    proposed = [row for row in rows if row['c_schedule_version_id'] == version_id]
    if not proposed or proposed[0]['c_schedule_status'] != 'candidate':
        raise HTTPException(409, detail={'code':'VERSION_NOT_CANDIDATE','message':'候选版本不存在或已处理'})
    candidate = [row for row in proposed if row['c_task_id']]
    if restricted and not candidate:
        raise HTTPException(403, detail={'code':'DATA_SCOPE_DENIED','message':'候选版本不在当前数据范围内'})
    formal = [row for row in rows if row['c_schedule_status'] == 'formal']
    current = [row for row in formal if row['c_task_id']]
    visible_formal = current if restricted else formal
    return {'candidateVersionNo': proposed[0]['c_schedule_version_no'],
            'currentVersionNo': visible_formal[0]['c_schedule_version_no'] if visible_formal else None,
            'expectedVersion': proposed[0]['n_expected_version'], 'scopeFiltered': restricted,
            **_adoption_task_impact(current, candidate)}


@router.post('/schedule-versions/{version_id}/adopt')
def adopt(version_id: str, body: AdoptRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_ADOPT'))):
    lock_adoption_state(db)
    # 基线对比与正式版本切换处于同一个受保护事务。
    row=db.execute(text("select c_schedule_status,c_schedule_version_type,n_expected_version,j_adoption_baseline from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='candidate' for update"),{'id':version_id}).mappings().first()
    if not row: raise HTTPException(409,detail={'code':'VERSION_NOT_CANDIDATE','message':'候选版本不存在或已处理'})
    if int(body.expected_version) != int(row['n_expected_version']): raise HTTPException(409,detail={'code':'VERSION_CONFLICT','message':'排产版本已被其他用户更新，请刷新后重试'})
    unavailable = db.execute(text("""select exists(select 1 from t_aps_task_schedule_task t
        where t.c_schedule_version_id=:id and t.c_task_status<>'cancelled' and not exists
        (select 1 from v_aps_effective_schedule_task active where active.c_task_id=t.c_task_id))"""),
        {'id':version_id}).scalar()
    is_rolling = row['c_schedule_version_type'] == 'rolling'
    if unavailable and is_rolling:
        raise HTTPException(409, detail={'code':'CANDIDATE_ORDERS_CHANGED','message':'候选需要更新',
            'versionId':version_id, **_rolling_retry(db, user['sub'], version_id)})
    if unavailable:
        cte, params, _ = visible_tasks(db, user['sub'])
        valid = set(db.execute(text(cte + """ select distinct t.c_order_id from visible_tasks t
            join v_aps_effective_schedule_task active using(c_task_id)
            where t.c_schedule_version_id=:id"""), {**params,'id':version_id}).scalars())
        original = db.execute(text("""select r.j_input_summary->'orderIds' from t_aps_version_schedule_version v
            join t_aps_run_algorithm_run r using(c_algorithm_run_id) where v.c_schedule_version_id=:id"""),
            {'id':version_id}).scalar() or []
        raise HTTPException(409, detail={'code':'CANDIDATE_ORDERS_CHANGED','message':'候选需要更新',
            'versionId':version_id,'remainingOrderIds':[oid for oid in original if oid in valid]})
    try:
        require_current_baseline(db, row['j_adoption_baseline'])
    except HTTPException as error:
        if is_rolling and error.detail['code'] in ('CANDIDATE_BASELINE_STALE', 'CANDIDATE_BASELINE_MISSING'):
            error.detail.update(_rolling_retry(db, user['sub'], version_id))
        raise
    task_count=db.execute(text('select count(*) from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':version_id}).scalar_one()
    if int(task_count or 0) <= 0:
        raise HTTPException(409,detail={'code':'VERSION_EMPTY','message':'候选版本没有可执行任务，不能采纳为空的正式排产版本'})
    validation=validate_version(db,version_id)
    if not validation['valid']:
        cte, params, restricted = visible_tasks(db,user['sub'])
        rows=db.execute(text(cte+''' select t.c_task_id,t.c_order_id from visible_tasks t
            where t.c_schedule_version_id=:id'''),{**params,'id':version_id}).mappings().all()
        allowed={r['c_task_id'] for r in rows}
        conflicts=[]
        for issue in validation['errors']:
            refs=set(issue.get('taskIds') or [])
            if issue.get('taskId'):
                refs.add(issue['taskId'])
            if not restricted or (refs and refs<=allowed):
                conflicts.append(issue)
        original=db.execute(text('''select r.j_input_summary->'orderIds' from t_aps_version_schedule_version v
            join t_aps_run_algorithm_run r using(c_algorithm_run_id) where v.c_schedule_version_id=:id'''),
            {'id':version_id}).scalar() or []
        visible_orders={r['c_order_id'] for r in rows}
        raise HTTPException(409,detail={'code':'CANDIDATE_CONSTRAINT_VIOLATION',
            'message':'候选版本不满足当前生产约束，请重新生成候选','conflicts':conflicts,
            **(_rolling_retry(db, user['sub'], version_id) if is_rolling else
               {'remainingOrderIds':[key for key in original if key in visible_orders]})})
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
def rolling_automation(db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    rule = scheduling_rule(db)
    return {**automation_schedule(),'enabled':rule['j_rule_snapshot'].get('automaticRolling',True)}


@router.post('/rolling-versions')
def rolling(body: RollingRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    return create_rolling_version(body, db, user)


@router.post('/rolling-replans', dependencies=[Depends(require_permission('SCHEDULE_ADOPT'))])
def replan_rolling(body: RollingReplanRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    if body.preview:
        return create_rolling_version(body, db, user, manual_replan=True, preview=True)
    # Use one transaction for the new plan and its validated promotion.
    lock_adoption_state(db)
    transaction = DeferredCommitSession(db)
    with db.begin_nested():
        result = create_rolling_version(body, transaction, user, manual_replan=True)
        result.update(adopt(result['scheduleVersionId'], AdoptRequest(expected_version=1), transaction, user))
    db.commit()
    return result


def create_rolling_version(body, db, user, *, report_cutoff=None, manual_replan=False, preview=False):
    if not preview:
        lock_plan_writer(db)
        adoption_baseline=current_adoption_baseline(db)
    source=db.execute(text("select c_schedule_version_no,c_rule_version_id,c_data_baseline_id,c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id"),{'id':body.schedule_version_id}).mappings().first()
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
    all_rows=db.execute(text(f'''select t.*,o.c_order_no,o.c_order_line_no,o.n_order_quantity,o.c_order_status as _order_status,o.b_source_excluded as _source_excluded,o.c_customer_id,o.c_customer_grade_snapshot,o.b_urgent,o.c_product_id,o.c_specification,o.d_customer_due_time,o.d_expected_arrival_time,p.c_process_code,p.c_process_name,p.n_standard_duration,p.j_process_constraints as _constraints,op.n_sequence_no,op.n_planned_quantity,
        dispatch.c_status as dispatch_status,progress.actual_quantity,progress.report_event_count,progress.explicit_completion,progress.last_production_report_at,
        case when t.c_task_status='completed' then progress.last_production_report_at end as _actual_completion_at{extra_progress}
        from v_aps_effective_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral ({DISPATCH_FACT}) dispatch on true
        cross join lateral ({progress_sql}) progress
        where t.c_schedule_version_id=:version order by t.d_plan_start_time'''),params).mappings().all()
    all_rows=[dict(row) for row in all_rows]
    paused_orders = {row['c_order_id'] for row in all_rows if is_plan_paused(row)}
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
            and row['c_order_id'] not in paused_orders
            and not row['_source_excluded'] and row['_order_status'] != 'source_excluded'
            and not below_minimum_order_quantity(row['n_order_quantity'])
            and can_split_reported(row)
        }
        if not requested:
            return {'status': 'skipped', 'reason': 'NO_ELIGIBLE_MES_REMAINDER'}
    if manual_replan:
        by_id = {row['c_task_id']: row for row in all_rows}
        excluded_orders = set(body.excluded_order_ids)
        selected_ids, split_ids = _default_rolling_tasks(all_rows)
        picked_orders = {by_id[task]['c_order_id'] for task in requested & selected_ids}
        selected_ids = {task for task in selected_ids if by_id[task]['c_order_id'] not in excluded_orders
                        and (not requested or by_id[task]['c_order_id'] in picked_orders)}
        missing = sorted(requested - by_id.keys())
        blocked = sorted((requested & by_id.keys()) - selected_ids)
        scoped_ids = _rolling_write_scope(db, user['sub'], selected_ids)
        if requested and scoped_ids != selected_ids:
            raise HTTPException(403, detail={'code':'DATA_SCOPE_DENIED','message':'所选订单的部分关联任务超出排程或采纳权限范围'})
        selected_ids = scoped_ids
        selected_orders = {by_id[task]['c_order_id'] for task in selected_ids}
    else:
        split_ids = {row['c_task_id'] for row in all_rows if row['c_task_id'] in requested and can_split_reported(row)}
        selected_ids, selected_orders, missing, blocked = rolling_task_selection(all_rows, requested or None, split_ids)
    if missing:
        released = db.execute(text("""select count(*) from t_aps_task_schedule_task t
            where t.c_schedule_version_id=:source and t.c_task_id=any(:ids) and not exists (
                select 1 from v_aps_effective_schedule_task active where active.c_task_id=t.c_task_id)
            """), {'source':body.schedule_version_id, 'ids':missing}).scalar_one()
        if released == len(missing):
            raise HTTPException(409, detail={'code':'CANDIDATE_ORDERS_CHANGED','message':'选单状态已更新',
                **_remaining_rolling_selection(db, user['sub'], body.schedule_version_id, list(dict.fromkeys(body.task_ids)))})
        raise HTTPException(404, detail={'code':'ROLLING_TASK_NOT_FOUND','message':'滚动任务不存在','taskIds':missing})
    reserved = [r['c_task_id'] for r in all_rows if r['c_task_id'] in blocked and r.get('dispatch_status')]
    if reserved:
        raise HTTPException(409, detail={'code':'TASK_DISPATCH_PROTECTED','taskIds':reserved,
            'message':'所选任务已进入 MES 派工批次，请先在原批次核对回执。'})
    if any(row['c_task_id'] in blocked and row['c_order_id'] in paused_orders for row in all_rows):
        raise HTTPException(409, detail={'code':'ORDER_TASKS_PAUSED',
            'message':'所选订单有已暂停工序，请先恢复后再滚动重排。'})
    if blocked:
        raise HTTPException(409, detail={'code':'ROLLING_TASK_FROZEN','message':'已执行、已下发或冻结任务不能作为滚动重排对象','taskIds':blocked})
    selected_rows = [row for row in all_rows if row['c_task_id'] in selected_ids]
    rule = scheduling_rule(db)
    if manual_replan:
        predecessors = _paused_predecessors(all_rows, selected_rows)
        predecessor_ids = [row['c_task_id'] for row in predecessors]
        selection = sorted((row['c_task_id'], row['c_task_status'], row['n_expected_version'],
                            row['n_plan_quantity'], row['actual_quantity']) for row in selected_rows)
        token = sha256(json.dumps([body.schedule_version_id, sorted(requested), sorted(excluded_orders),
                                   rule['c_rule_version_id'], selection, predecessor_ids],
                                 default=str).encode()).hexdigest()
        if body.selection_token and body.selection_token != token:
            raise HTTPException(409, detail={'code':'ROLLING_PREVIEW_CHANGED','message':'所选任务或报工数据已变更，请重新查看重排范围'})
        if preview:
            qty = sum(_rolling_remaining(row) for row in selected_rows)
            paused_rows = [row for row in all_rows if row['c_task_status'] == 'paused'
                           and row['c_order_id'] in selected_orders and _rolling_remaining(row) > 0]
            visible_ids = selected_ids | {row['c_task_id'] for row in paused_rows}
            if visible_ids:
                cte, scope, restricted = visible_tasks(db, user['sub'], effective_only=True)
                if restricted:
                    visible_ids = set(db.execute(text(cte + ' select c_task_id from visible_tasks where c_task_id=any(:ids)'),
                                                 {**scope,'ids':sorted(visible_ids)}).scalars())
            order_groups = _rolling_order_groups(selected_rows, paused_rows, visible_ids)
            displayed_ids = {task['taskId'] for group in order_groups for task in group['tasks']}
            return {'sourceVersionId':body.schedule_version_id,'sourceVersionNo':source['c_schedule_version_no'],
                    'selectedTaskCount':len(requested or selected_ids),'affectedTaskCount':len(selected_ids),
                    'affectedOrderCount':len(selected_orders),
                    'affectedProductionOrderCount':len({row['c_order_no'] or row['c_order_id'] for row in selected_rows}),
                    'pausedTaskCount':sum(row['c_task_status']=='paused' for row in all_rows),
                    'pausedPredecessors':[
                        {'taskId':row['c_task_id'],'orderNo':row['c_order_no'],'productId':row['c_product_id'],
                         'processName':row['c_process_name'] or row['c_process_code']}
                        for row in predecessors if row['c_task_id'] in displayed_ids],
                    'orderGroups':order_groups,
                    'remainingQuantity':qty,'selectionToken':token,
                    'latestReportAt':max((row['last_production_report_at'] for row in all_rows
                                          if row['last_production_report_at']), default=None)}
        if not selected_rows:
            raise HTTPException(422, detail={'code':'ROLLING_SELECTION_EMPTY','message':'当前没有可重排的未暂停任务'})
    vid=new_id('roll'); no='ROLL-'+vid[-8:]
    db.execute(text("insert into t_aps_version_schedule_version (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values (:id,:no,'rolling','candidate',:rule,:base,:by)"),{'id':vid,'no':no,'rule':rule['c_rule_version_id'],'base':source['c_data_baseline_id'],'by':user['sub']})
    save_adoption_baseline(db, vid, adoption_baseline)
    rows=[dict(row) for row in selected_rows]
    previous = {}
    for row in sorted((r for r in all_rows if occupies_plan_capacity(r)),
                      key=lambda r:(r['d_plan_start_time'],r['c_task_id'])):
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
        remaining = _rolling_remaining(row)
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
                # A restored task keeps its last validated processing minutes
                # as a duration fallback after the equipment and time are released.
                old = saved if row['c_task_status'] == PENDING_SCHEDULE else valid_schedule_details(row)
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
    solved = _solve_rolling_cp_sat(db,rolling_rows,[*inherited_rows,*completed_rows],datetime.now(timezone.utc).replace(second=0,microsecond=0),rule)
    for row in [*inherited_rows,*completed_rows]:
        db.execute(text("""insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            values (:task,:ver,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,:expected,cast(:details as jsonb))"""),
            {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':row['c_resource_id'],
             'start':row['d_plan_start_time'],'end':row['d_plan_end_time'],'qty':row['n_plan_quantity'],
             'status':row['c_task_status'], 'reason':row['c_freeze_reason'],
             'frozen':row['b_frozen'],'expected':row.get('n_expected_version') or 1,'details':json.dumps(inherited_details(row))})
        inherited_count+=1
    for row,resource,start,end in solved:
        db.execute(text("""insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,j_schedule_details)
            values (:task,:ver,:order,:process,:resource,:start,:end,:qty,'planned',:reason,false,cast(:details as jsonb))"""),
            {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':resource,
             'start':start,'end':end,'qty':row['_remaining'],'reason':None,'details':json.dumps({**schedule_details(row['_solved']),
                 **({'rollingSplit':row['_rolling_split']} if row.get('_rolling_split') else {})})})
        inserted_count+=1
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'ROLLING_CREATE','schedule_version',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':vid,'after':json.dumps({'sourceVersionId':body.schedule_version_id,
            'taskIds':list(dict.fromkeys(body.task_ids)) if body.task_ids else sorted(requested or selected_ids),
            'taskCount':inserted_count,'inheritedTaskCount':inherited_count})})
    db.commit()
    result = {'scheduleVersionId':vid,'scheduleVersionNo':no,'status':'candidate','taskCount':inserted_count,
              'inheritedTaskCount':inherited_count}
    return result

@router.post('/schedule-versions/compare')
def compare_versions(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    ids=payload.get('versionIds') or payload.get('version_ids') or []
    if len(ids)<2: raise HTTPException(422,detail={'code':'COMPARE_REQUIRES_TWO','message':'至少选择两个排产版本'})
    cte, params, restricted = visible_tasks(db, user['sub'])
    rows=db.execute(text(cte + " select c_schedule_version_id,c_schedule_version_no,c_schedule_status,c_schedule_version_type,c_rule_version_id,c_data_baseline_id,d_create_time from t_aps_version_schedule_version where c_schedule_version_id = any(:ids) and (not :restricted or c_schedule_version_id in (select c_schedule_version_id from visible_tasks))"),{**params,'ids':ids,'restricted':restricted}).mappings().all()
    summaries=[]
    for row in rows:
        metrics=db.execute(text(cte + " select count(*) as task_count,count(*) filter (where d_plan_end_time>o.d_customer_due_time) as late_count,max(d_plan_end_time) as latest_end from visible_tasks t left join t_ord_base_production_order o on o.c_order_id=t.c_order_id where t.c_schedule_version_id=:id"),{**params,'id':row['c_schedule_version_id']}).mappings().one()
        summaries.append({**dict(row),**dict(metrics)})
    return {'items':summaries,'differences':{'versions':len(rows)}}

@router.get('/rolling-comparison')
def rolling_comparison(version_id: str | None = None, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_VERSION_VIEW', action='read'))):
    cte, params, restricted = visible_tasks(db, user['sub'], current_formal=True)
    current=db.execute(text(cte + " select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' and (not :restricted or c_schedule_version_id in (select c_schedule_version_id from visible_tasks)) order by d_adopted_time desc nulls last limit 1"),{**params,'restricted':restricted}).scalar()
    if version_id and version_id != current: raise HTTPException(409, detail={'code':'VERSION_NOT_CURRENT_FORMAL','message':'只能查询当前正式版本的滚动对比'})
    version=version_id or current
    if not version: return {'versionId':None,'items':[]}
    rows=db.execute(text(cte + f''' select dispatch.c_status as dispatch_status,dispatch.c_first_batch_id as dispatch_batch,t.b_frozen,t.c_freeze_reason,t.j_schedule_details,t.c_task_id,t.c_order_id,t.c_order_process_id,t.c_resource_id,t.n_plan_quantity,t.d_plan_start_time,t.d_plan_end_time,t.c_task_status,
        o.c_order_status,o.n_order_quantity,op.n_sequence_no,o.j_route_snapshot->>'erpBusinessStatus' as erp_business_status,o.c_order_no,o.c_product_id,o.c_route_id,o.c_route_code,p.c_process_name,p.c_process_code,o.d_customer_due_time,
        route_path.c_route_process_path,
        progress.actual_quantity,progress.report_event_count,progress.explicit_completion
        from visible_tasks t
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral (select coalesce(nullif(t.j_schedule_details->>'routePath',''), (
            select string_agg(coalesce(p2.c_process_name,p2.c_process_code), ' → ' order by op2.n_sequence_no)
            from t_ord_route_order_process op2 join t_mst_route_process p2 on p2.c_process_id=op2.c_process_id
            where op2.c_order_id=o.c_order_id and exists (select 1 from visible_tasks chain_task
                where chain_task.c_order_process_id=op2.c_order_process_id and chain_task.c_schedule_version_id=t.c_schedule_version_id)
        )) as c_route_process_path) route_path on true
        left join lateral ({DISPATCH_FACT}) dispatch on true
        cross join lateral ({REPORT_PROGRESS_SQL}) progress
        where t.c_schedule_version_id=:version
        order by t.d_plan_start_time'''),{**params,'version':version}).mappings().all()
    write_cte, write_params, write_restricted = visible_tasks(
        db, user['sub'], effective_only=True, permission_code='TASK_ADJUST', action='write')
    editable_ids = set()
    if write_restricted:
        editable_ids = set(db.execute(text(write_cte + """ select c_task_id from visible_tasks
            where c_schedule_version_id=:version"""), {**write_params, 'version':version}).scalars())
    paused_orders = {row['c_order_id'] for row in rows if is_plan_paused(row)}
    default_ids, _ = _default_rolling_tasks(rows)
    default_ids = _rolling_write_scope(db, user['sub'], default_ids)
    items=[]
    for row in rows:
        item=dict(row)
        item['has_report']=bool(item['report_event_count'])
        item['can_roll_reported'] = item['c_order_id'] not in paused_orders and can_split_reported(item)
        item['can_roll_default'] = item['c_task_id'] in default_ids
        item['can_change_plan_status'] = can_change_plan_status(item) and (
            not write_restricted or item['c_task_id'] in editable_ids)
        item.pop('j_schedule_details')
        explicit_completion = item.pop('explicit_completion')
        item['completed_by_tolerance'] = item.get('c_freeze_reason') == TOLERANCE_COMPLETION_REASON and not explicit_completion
        item['completionReviewRequired'] = bool(item['c_task_status']=='completed' and
            item.get('erp_business_status') not in ('已完工','完工','结案','结算') and
            (explicit_completion or item.get('c_freeze_reason') in (TOLERANCE_COMPLETION_REASON,'累计报工已达到或超过任务计划数量','MES完成报工')))
        item['quantity_difference'] = item['actual_quantity'] - item['n_plan_quantity'] if item['has_report'] else None
        item['rolling_quantity']=_rolling_remaining(item)
        items.append(item)
    return {'versionId':version,'completionTolerance':float(COMPLETION_TOLERANCE),'items':items,'totalPlanQuantity':sum((x['n_plan_quantity'] or 0) for x in items),'totalActualQuantity':sum((x['actual_quantity'] or 0) for x in items),'totalRollingQuantity':sum(x['rolling_quantity'] for x in items if x['can_roll_default'])}
