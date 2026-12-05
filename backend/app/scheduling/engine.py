from app.services.order_quantity import below_minimum_order_quantity
from app.services.operation_quantity import apply_rolling_operation_quantities
from app.services.execution_completion import REPORT_PROGRESS_SQL, remaining_to_schedule
from app.services.material_status import material_allows_schedule, purchase_material_gate_sql
from app.services.dispatch_boundary import DISPATCH_FACT, is_plan_paused
from app.services.workshop_binding import process_workshops
from datetime import datetime, timedelta, timezone
import json
from time import monotonic
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.services.schedule_rules import scheduling_rule, grade_order
from app.services.ids import new_id
from app.services.adoption_baseline import current_adoption_baseline, save_adoption_baseline, lock_plan_writer
from app.services.order_schedule_state import PREVIEWED_ORDER_SQL
from app.services.customer_grade import current_customer_grade
from app.scheduling.outsource_inputs import route_snapshot, effective_order_steps, load_order_policies, process_policy, committed_parts, RECEIVED, device_bindings, device_changeovers, device_times
from app.scheduling.configuration_diagnostics import ConfigurationDiagnostics, attach_run_issues, missing_route_issue, process_target
from app.scheduling.occupancy import occupies_plan_capacity
from app.scheduling.mes_intake import approved_mes_reports, mes_handoff, mes_reports_fingerprint
from app.scheduling.outsource_capacity import assess_outsource
from app.scheduling.work_details import schedule_details
from app.scheduling.risks import persist_deadline_risks
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import MAX_SCHEDULE_SOLVE_SECONDS, UnifiedCPSATSolver
from app.scheduling.rolling_work import (
    insert_inherited_task, prepare_rolling_work, rolling_capability_conflicts, rolling_changes,
    rolling_planning_tasks, rolling_quantity_conflicts,
    replanned_details, unchanged_dispatch,
)
from app.scheduling.solver_result import SolverResult
from app.services.duration import duration_for_quantity
from collections import defaultdict


def _batch_scope(db, source_version_id):
    source = db.execute(text("""select v.c_rule_version_id,r.j_input_summary
        from t_aps_version_schedule_version v join t_aps_run_algorithm_run r using (c_algorithm_run_id)
        where v.c_schedule_version_id=:id and r.c_run_type='schedule'"""), {'id':source_version_id}).mappings().first()
    summary = source['j_input_summary'] if source else {}
    order_ids = (summary or {}).get('orderIds') or [
        row['orderId'] for row in (summary or {}).get('orders', ()) if row.get('orderId')]
    if not order_ids:
        raise HTTPException(409, detail={'code':'SCHEDULE_BATCH_MISSING','message':'该排产记录没有可恢复的订单批次'})
    batch_id = summary.get('batchVersionId') or source_version_id
    db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_version_id=:id for update"),
               {'id':batch_id}).one()
    return list(dict.fromkeys(order_ids)), batch_id, source['c_rule_version_id']


def _batch_formal_tasks(db, order_ids):
    rows = db.execute(text(f"""select t.c_task_id,t.c_order_id,t.c_order_process_id,t.n_plan_quantity,t.c_task_status,
            t.b_frozen,t.c_freeze_reason,t.j_schedule_details,dispatch.c_status as dispatch_status,
            coalesce(t.j_schedule_details->>'processingMode','inhouse')='outsource' as outsourced,
            t.c_task_status in ('dispatched','running','in_progress','completed','cancelled','paused')
            or t.b_frozen or t.c_freeze_reason is not null or progress.report_event_count > 0
            or dispatch.c_task_id is not null as protected
        from v_aps_effective_schedule_task t join t_aps_version_schedule_version v using (c_schedule_version_id)
        left join lateral ({DISPATCH_FACT}) dispatch on true
        cross join lateral ({REPORT_PROGRESS_SQL}) progress
        where v.c_schedule_status='formal' and t.c_order_id=any(:ids)"""), {'ids':order_ids}).mappings()
    by_order = defaultdict(list)
    for row in rows:
        by_order[row['c_order_id']].append(row)
    return by_order


def _run_schedule_unified(db, *, order_ids, rule_version_id, created_by, started,
                          baseline, run_id, version_id, version_no, operations,
                          resource_rows, order_count, conflicts,
                          order_snapshot, batch_id, source_version_id, replaceable, retained, rule_snapshot,
                          require_ready=False):
    """Persist a primary result produced by the shared CP-SAT contract.

    Database/version handling stays here; variable construction and hard
    constraints live exclusively in ``UnifiedCPSATSolver``.
    """
    # Rejected orders must retain their existing formal occupancy/tasks when
    # another eligible order in the same request is scheduled.
    requested_order_ids = list(order_ids)
    order_ids = sorted({operation['order_id'] for operation in operations})
    replaced = [task for oid in order_ids for task in replaceable.get(oid, ())]
    # Keep customer priority in the snapshot so every scenario receives the
    # same deterministic ordering metadata, while the solver still optimizes
    # the complete feasible set globally.
    # Changing a variant or reordering its operations can replace every order-
    # process ID. Repreparation follows the rescheduled order, including its new steps.
    previously_planned = set(db.execute(text('''select distinct t.c_order_id from v_aps_effective_schedule_task t
        join t_aps_version_schedule_version v using (c_schedule_version_id)
        where t.c_order_id=any(:orders) and v.d_adopted_time is not null and t.c_task_status<>'cancelled' '''),
        {'orders':order_ids}).scalars())
    normalized = []
    for operation in operations:
        normalized.append({
            'task_id': operation['task_id'],
            'order_id': operation['order_id'],
            'process_id': operation['process_id'],
            'product_id': operation.get('product_id'),
            'quantity': operation.get('quantity') or 0,
            'remaining_quantity': operation.get('quantity') or 0,
            'duration_minutes': operation.get('duration') or operation.get('run_duration') or 1,
            'resource_candidates': operation.get('resource_candidates') or
                (operation.get('constraints') or {}).get('resourceCandidates') or [],
            'due_time': operation.get('order_due'),
            'earliest_start': operation.get('expected_arrival_time'),
            'movable': True,
            'metadata': {
                'constraints': operation.get('constraints') or {},
                'route_snapshot': operation.get('route_snapshot') or {},
                'route_handoff_at': operation.get('route_handoff_at'),
                'reprepare_tooling': operation['order_id'] in previously_planned,
                'specification': operation.get('specification'),
                'process_code': operation.get('process_code'),
                'process_name': operation.get('process_name'),
                'sequence': operation.get('sequence') or 0,
                'customer_grade': operation.get('customer_grade') or 'C',
                'urgent': bool(operation.get('urgent')),
                'resource_duration_minutes': operation.get('resource_duration_minutes') or {},
                'resource_setup_minutes': operation.get('resource_setup_minutes') or {},
                'resource_changeover_minutes': operation.get('resource_changeover_minutes') or {},
            },
        })
    # The planning window must cover working-calendar capacity, not only twice
    # the raw task minutes.  With split shifts and setup time, a large order
    # can legitimately span several calendar days; a short horizon made the
    # solver report infeasible before it could reach the next available shift.
    all_rows = [dict(row) for row in db.execute(text(f"""
        select t.*,op.n_sequence_no,op.n_planned_quantity,op.c_process_status as c_order_process_status,
            o.c_product_id,o.c_order_no,o.c_order_line_no,o.c_route_id,o.c_route_code,o.c_specification,o.c_customer_id,
            o.c_customer_grade_snapshot,o.n_order_quantity,o.d_customer_due_time,o.b_urgent,o.b_source_excluded,o.c_order_status,
            o.j_route_snapshot->'erpImposition' as imposition,
            material_gate.c_material_ready_status,material_gate.d_expected_arrival_time,
            p.c_process_code,p.c_process_name,p.j_process_constraints as _constraints,p.n_standard_duration,
            dispatch.c_status as dispatch_status,dispatch.c_task_id as dispatch_task_id,
            progress.actual_quantity,progress.report_event_count,progress.explicit_completion,progress.last_production_report_at,
            case when t.c_task_status='completed' or progress.explicit_completion
                 then progress.last_production_report_at end as _actual_completion_at
        from v_aps_effective_schedule_task t
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        {purchase_material_gate_sql()}
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral ({DISPATCH_FACT}) dispatch on true
        left join lateral ({REPORT_PROGRESS_SQL}) progress
            on t.c_task_status in ('planned','ready','dispatched','running','in_progress','completed','pending_schedule')
        where v.c_schedule_status='formal'
          order by t.d_plan_start_time,t.c_task_id
    """)).mappings().all()]
    selected_rows, split_ids = [], set()
    if normalized and all_rows:
        from app.api.scheduling import _default_rolling_tasks, _rolling_write_scope
        eligible, split_ids = _default_rolling_tasks(all_rows, revise_dispatches=True)
        requested = set(requested_order_ids)
        possible = [row for row in all_rows if row['c_task_id'] in eligible and row['c_order_id'] not in requested]
        allowed = _rolling_write_scope(db, created_by, [row['c_task_id'] for row in possible])
        # A partial permission scope must not replace only part of an old order.
        restricted_orders = {row['c_order_id'] for row in possible if row['c_task_id'] not in allowed}
        selected_rows = [row for row in possible if row['c_order_id'] not in restricted_orders]

    joint_ids = {row['c_task_id'] for row in selected_rows}
    apply_rolling_operation_quantities(all_rows, {row['c_task_id'] for row in selected_rows
        if row['c_task_id'] not in split_ids and row['c_task_status'] != 'dispatched'})
    quantity_conflicts = rolling_quantity_conflicts(selected_rows)
    joint_rows, formal_rows, preserved_parts = prepare_rolling_work(
        db, all_rows, selected_rows if not quantity_conflicts else [], split_ids)
    capability_conflicts = rolling_capability_conflicts(db, joint_rows, resource_rows, started)
    for issue in capability_conflicts:
        issue['message'] = f"正式计划中的工序未通过联排校验，{issue['message']}"
    input_conflicts = quantity_conflicts + capability_conflicts
    movable = rolling_planning_tasks(db, joint_rows)
    source_ids = {part['c_task_id']:part['_source_task_id'] for part in joint_rows}
    originals = {row['c_task_id']:row for row in selected_rows}
    rescheduled = {part_id:originals[source_id] for part_id,source_id in source_ids.items()}
    release = max([started] + [task['earliest_start'] for task in [*normalized,*movable] if task['earliest_start']]
                  + [row['d_plan_end_time'] for row in all_rows if row['d_plan_end_time']])
    planning_minutes = sum(task['duration_minutes'] for task in [*normalized,*movable])
    planning_horizon = max(14 * 1440, int((release-started).total_seconds()/60) + 1 + max(1440, planning_minutes * 4))

    workshops = process_workshops(db)
    deadline = monotonic() + MAX_SCHEDULE_SOLVE_SECONDS
    weights = grade_order(rule_snapshot)

    def solve_tasks():
        excluded = set(replaced)
        formal = [row for row in formal_rows if row['c_task_id'] not in excluded and occupies_plan_capacity(row)]
        snapshot = build_planning_snapshot(process_workshops=workshops, data_baseline_id=baseline,
            rule_version_id=rule_version_id, tasks=[*normalized, *movable], resources=resource_rows,
            formal_occupancy=formal, allow_empty=True)
        if input_conflicts:
            return snapshot, formal, SolverResult(status='infeasible',solver_status='infeasible',conflicts=input_conflicts)
        seconds = max(.001, deadline - monotonic())
        solver = UnifiedCPSATSolver(db, started, planning_horizon, max_time_seconds=seconds, workers=8, grade_order=weights)
        return snapshot, formal, solver.solve(snapshot, scenario_policy('primary'))

    snapshot, formal_occupancy, result = solve_tasks()
    blocked_orders = {issue.get('orderId') for issue in result.conflicts
                      if issue['code'] in ('WORKSHOP_CALENDAR_UNAVAILABLE','RESOURCE_WAITING_FOR_COMPLETION')} & set(order_ids)
    if not require_ready and result.status == 'infeasible' and blocked_orders and blocked_orders != set(order_ids):
        attach_run_issues(db, result.conflicts, operations, order_snapshot, resource_rows, formal_occupancy)
        conflicts.extend(issue for issue in result.conflicts if issue.get('orderId') in blocked_orders)
        normalized = [task for task in normalized if task['order_id'] not in blocked_orders]
        replaced = [task for oid in order_ids if oid not in blocked_orders for task in replaceable.get(oid, ())]
        snapshot, formal_occupancy, result = solve_tasks()
    adjusted_orders, adjusted_tasks = rolling_changes(result.tasks, rescheduled)
    joint_order_count = len({row['c_order_id'] for row in selected_rows})
    input_summary = {
        'scenario': 'primary',
        'ruleSnapshot': rule_snapshot,
        'snapshotId': snapshot.snapshot_id,
        'taskCount': len(snapshot.tasks),
        'orderCount': order_count,
        'orderIds': requested_order_ids,
        'batchVersionId': batch_id,
        'reflowOrderCount':joint_order_count,
        'sourceVersionId': source_version_id,
        # Persist the exact order set used to build the candidate.  The APS
        # record drawer uses this snapshot as the initial version when it is
        # reopened after a page refresh; relying on an in-memory JS snapshot
        # made the same run appear as “初始快照未找到 / 0 单”.
        'orders': list(order_snapshot or []),
    }
    db.execute(text("update t_aps_run_algorithm_run set j_input_summary=cast(:summary as jsonb) where c_algorithm_run_id=:run"), {
        'run': run_id,
        'summary': json.dumps(input_summary, ensure_ascii=False, default=str),
    })
    solver_status=result.status
    # CP-SAT treats an empty model as feasible. A selected order with no
    # executable operations is a data failure, so it must remain infeasible
    # and must never be presented as a successful empty schedule.
    if not operations and conflicts:
        solver_status = 'infeasible'
    task_count=0
    scheduled_order_ids=set()
    objective=result.objective_value
    for issue in result.conflicts:
        if source := rescheduled.get(issue.get('taskId')):
            issue.update(orderId=source['c_order_id'],orderNo=source['c_order_no'],
                         productId=source['c_product_id'],processName=source['c_process_name'])
    conflicts.extend(result.conflicts)
    if solver_status in ('optimal', 'feasible', 'timeout_with_solution'):
        operation_by_id={item['task_id']: item for item in operations}
        joint_by_id = {row['c_task_id']:row for row in joint_rows}
        for item in result.tasks:
            operation=operation_by_id.get(item['task_id'], {})
            persisted_task_id = new_id('task')
            source = rescheduled.get(item['task_id'])
            part = joint_by_id.get(item['task_id'])
            if part and unchanged_dispatch(part, item):
                insert_inherited_task(db, version_id, source)
                continue
            details = replanned_details(part, item) if part else schedule_details(item)
            db.execute(text('''insert into t_aps_task_schedule_task
                (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,
                 d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,j_schedule_details)
                values (:task,:version,:order,:process,:resource,:start,:end,:qty,:status,cast(:details as jsonb))'''), {
                'task': persisted_task_id, 'version': version_id,
                'order': item['order_id'], 'process': item['process_id'],
                'resource': item['resource_id'], 'start': item['start'], 'end': item['end'],
                'details': json.dumps(details),
                'qty': operation.get('quantity') or item.get('quantity') or 0,
                'status': 'planned',
            })
            if source is None:
                task_count += 1
                scheduled_order_ids.add(item['order_id'])
    elif not conflicts:
        conflicts.append({'code': 'HARD_CONSTRAINT_INFEASIBLE', 'reason': '统一 CP-SAT 模型无可行解'})

    if solver_status in ('optimal', 'feasible', 'timeout_with_solution') and task_count:
        for row in preserved_parts:
            insert_inherited_task(db, version_id, row)
        db.execute(text("update t_ord_base_production_order set c_order_status='scheduling',d_update_time=now() where c_order_id = any(:ids) and c_order_status not in ('scheduled','dispatched','partially_dispatched','running','completed','cancelled')"), {'ids': list(scheduled_order_ids)})
        # Carry forward the actual execution facts for every fixed formal task.
        db.execute(text("""insert into t_aps_task_schedule_task
            (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,
             d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            select :prefix||right(t.c_task_id,32),:version,t.c_order_id,t.c_order_process_id,
                   t.c_resource_id,t.d_plan_start_time,t.d_plan_end_time,t.n_plan_quantity,
                   t.c_task_status,t.c_freeze_reason,t.b_frozen,t.n_expected_version,
                   coalesce(t.j_schedule_details,'{}'::jsonb)
                   || coalesce(cast(:tooling as jsonb)->t.c_task_id,'{}'::jsonb)
                   || jsonb_build_object('executionSourceTaskIds',
                     coalesce(t.j_schedule_details->'executionSourceTaskIds','[]'::jsonb) || to_jsonb(t.c_task_id::text))
            from v_aps_effective_schedule_task t
            join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
            where v.c_schedule_status='formal' and not (t.c_task_id=any(:replaced))"""), {
            'prefix': new_id('carry')[:16], 'version': version_id, 'replaced': sorted(set(replaced) | joint_ids),
            'tooling': json.dumps(result.inherited_tooling),
        })
        if source_version_id:
            db.execute(text("""update t_aps_version_schedule_version v set c_schedule_status='archived',d_update_time=now()
                from t_aps_run_algorithm_run r where v.c_algorithm_run_id=r.c_algorithm_run_id
                  and v.c_schedule_status='candidate' and v.c_schedule_version_id<>:new
                  and (v.c_schedule_version_id=:batch or r.j_input_summary->>'batchVersionId'=:batch)"""),
                {'new':version_id,'batch':batch_id})

    joint_diagnostics = [*selected_rows, *({**row,'c_task_id':part_id} for part_id,row in rescheduled.items())]
    attach_run_issues(db, [c for c in conflicts if c not in result.warnings and not c.get('configIssues')], operations,
                      order_snapshot, resource_rows, [*formal_occupancy,*joint_diagnostics])
    capacity_issues=[issue for issue in conflicts if issue.get('code') in
                     ('HARD_CONSTRAINT_INFEASIBLE','OUTSOURCE_PLAN_INFEASIBLE')]
    if capacity_issues:
        from app.scheduling.constraint_model import ConstraintService
        from app.services.schedule_visibility import visible_tasks
        catalog=ConstraintService(db,started,planning_horizon)
        resources={r['c_resource_id'] for op in operations for r in
                   catalog.candidate_resources(op,op.get('product_id'),resource_rows)}
        cte,params,_=visible_tasks(db,created_by,current_formal=True)
        occupied_ids = [row['c_task_id'] for row in formal_occupancy]
        spans=db.execute(text(cte+""" select t.c_task_id as "taskId",r.c_resource_code as device,r.c_workshop_code as workshop,
                t.d_plan_start_time as start,t.d_plan_end_time as "end"
            from visible_tasks t join t_aps_version_schedule_version v using(c_schedule_version_id)
            join t_res_base_resource r using(c_resource_id) where v.c_schedule_status='formal'
            and t.c_task_id=any(:occupied) and t.c_resource_id=any(:resources)
            and t.d_plan_end_time>:start and t.d_plan_start_time<:finish
            order by t.d_plan_start_time,r.c_resource_code"""),
            {**params,'occupied':occupied_ids,'resources':sorted(resources),'start':started,'finish':started+timedelta(minutes=planning_horizon)}).mappings()
        periods=[{**row,'start':row['start'].isoformat(),'end':row['end'].isoformat()} for row in spans]
        for conflict in capacity_issues:
            for issue in conflict.get('configIssues',[]):
                issue['occupiedPeriods']=periods
    pending = [oid for oid in requested_order_ids if oid not in scheduled_order_ids and oid not in retained]
    persist_deadline_risks(db, version_id)
    for conflict in conflicts:
        conflict_reason = conflict.get('reason') or conflict.get('message') or '排程约束未满足，任务无法按当前资源和日历执行'
        db.execute(text("""insert into t_aps_risk_schedule_risk
            (c_risk_id,c_schedule_version_id,c_risk_level,c_risk_type,c_reason_code,j_impact_data)
            values (:risk,:version,'高','排程冲突','SCHEDULE_CONFLICT',cast(:impact as jsonb))"""), {
            'risk': new_id('risk'), 'version': version_id,
            'impact': json.dumps({**conflict, 'reasonCode': 'SCHEDULE_CONFLICT', 'reasonText': conflict_reason}, ensure_ascii=False, default=str),
        })
    finished=datetime.now(timezone.utc)
    output_summary = {'taskCount': task_count, 'orderCount': order_count,
                      'scheduledOrderIds': sorted(scheduled_order_ids), 'pendingOrderIds': pending,
                      'retainedOrderIds': sorted(retained),
                      'adjustedOrderCount':adjusted_orders, 'adjustedTaskCount':adjusted_tasks,
                      'reflowOrderCount':joint_order_count,
                      'solverStatus': solver_status, 'warnings':result.warnings,
                      'algorithmPipeline': ['UNIFIED_CPSAT']}
    db.execute(text("""update t_aps_run_algorithm_run set c_solver_status=:status,
        n_solve_time_ms=:ms,n_objective_value=:objective,j_output_summary=cast(:summary as jsonb),
        j_conflict_summary=cast(:conflicts as jsonb),d_end_time=:end
        where c_algorithm_run_id=:run"""), {
        'status': solver_status, 'ms': int((finished-started).total_seconds()*1000),
        'objective': objective,
        'summary': json.dumps(output_summary, ensure_ascii=False),
        'conflicts': json.dumps(conflicts, ensure_ascii=False, default=str),
        'end': finished, 'run': run_id,
    })
    # A schedule run is a user-visible business operation.  Previously only
    # adoption/adjustment actions wrote audit rows, so the operation log was
    # empty immediately after executing the engine.  Write the run outcome in
    # the same transaction as the candidate and its tasks.
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,
         j_after_data,c_result_status,c_failure_reason)
        values (:log,:user,'SCHEDULE_RUN','schedule_version',:version,
                cast(:after as jsonb),:result,:reason)"""), {
        'log': new_id('audit'), 'user': created_by, 'version': version_id,
        'after': json.dumps({
            'scheduleVersionId': version_id,
            'scheduleVersionNo': version_no,
            'algorithmRunId': run_id,
            'status': 'candidate',
            **output_summary,
            'orderIds': requested_order_ids,
        }, ensure_ascii=False),
        'result': 'success' if solver_status in ('optimal', 'feasible', 'timeout_with_solution') and task_count else 'failure',
        'reason': None if solver_status in ('optimal', 'feasible', 'timeout_with_solution') and task_count else (conflicts[0].get('reason') if conflicts else '排产未生成任务'),
    })
    # Empty/failed candidates must not look executable in the record drawer.
    # Keep the version row for traceability, but mark it archived so it cannot
    # be adopted or loaded as a valid APS result.
    if not (solver_status in ('optimal', 'feasible', 'timeout_with_solution') and task_count):
        db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived',d_update_time=now() where c_schedule_version_id=:id and c_schedule_status='candidate'"), {'id': version_id})
    db.commit()
    return {'scheduleVersionId': version_id, 'scheduleVersionNo': version_no,
            'algorithmRunId': run_id, 'solverStatus': solver_status,
            'scheduledOrderIds': sorted(scheduled_order_ids),
            'batchVersionId': batch_id, 'batchOrderCount':len(requested_order_ids),
            'pendingOrderIds': pending,'retainedOrderIds': sorted(retained),
            'taskCount': task_count, 'adjustedOrderCount':adjusted_orders, 'adjustedTaskCount':adjusted_tasks,
            'reflowOrderCount':joint_order_count,
            'conflicts': conflicts, 'warnings':result.warnings,
            'algorithmPipeline': ['UNIFIED_CPSAT']}


def run_schedule(db: Session, order_ids: list[str], rule_version_id: str, algorithm_mode: str,
                 created_by: str, *, pending_only: bool = False, source_version_id: str | None = None,
                 require_ready: bool = False) -> dict:
    # Plan on whole-minute boundaries.  Keeping wall-clock seconds in the
    # solver origin turns an 08:00 calendar boundary into values such as
    # 07:59:49 in persisted task timestamps.
    lock_plan_writer(db)
    order_ids = list(dict.fromkeys(order_ids))
    version_id = new_id('cand')
    batch_id = version_id
    if source_version_id:
        batch_orders, batch_id, _ = _batch_scope(db, source_version_id)
        if order_ids and not set(order_ids).issubset(batch_orders):
            raise HTTPException(422, detail={'code':'SCHEDULE_BATCH_ORDER_MISMATCH','message':'重新排程的订单必须来自原批次'})
        order_ids = order_ids or batch_orders
    elif not order_ids:
        raise HTTPException(422, detail={'code':'ORDER_IDS_REQUIRED','message':'至少选择一条待排产订单'})
    active_rule = scheduling_rule(db, rule_version_id)
    rule_version_id = active_rule['c_rule_version_id']
    # Two concurrent runs may select the same orders in opposite UI order.
    # Lock their order routes consistently before materializing any steps.
    db.execute(text("""select c_order_id from t_ord_base_production_order where c_order_id=any(:ids)
        order by c_order_id for update"""), {'ids':order_ids}).all()
    from app.api.orders import _order_scope_allowed
    selection = db.execute(text("""select c_order_id,c_order_no,c_customer_id,c_order_status,b_source_excluded,b_locked,j_route_snapshot->>'erpBusinessStatus' as erp_status from t_ord_base_production_order
        where c_order_id=any(:ids)"""), {'ids':order_ids}).mappings().all()
    if any(not _order_scope_allowed(db, created_by, row, permission_code='SCHEDULE_RUN', action='write') for row in selection):
        raise HTTPException(403, detail={'code':'DATA_SCOPE_DENIED','message':'所选订单超出当前账号的排程范围'})
    terminal = {'已完工', '完工', '结案', '结算'}
    if any(row['erp_status'] in terminal for row in selection):
        valid = {row['c_order_id'] for row in selection if row['erp_status'] not in terminal
                 and row['b_locked'] and not row['b_source_excluded']
                 and (source_version_id or row['c_order_status'] not in
                      ('scheduled','dispatched','partially_dispatched','running','completed','cancelled','source_excluded'))}
        raise HTTPException(409, detail={'code':'CANDIDATE_ORDERS_CHANGED','message':'选单状态已更新',
            'remainingOrderIds':[oid for oid in order_ids if oid in valid]})
    if pending_only and not source_version_id:
        # Another workstation can finish a preview while this request waits for the order locks.
        previewed = db.execute(text(f"""select o.c_order_id from t_ord_base_production_order o
            where o.c_order_id=any(:ids) and ({PREVIEWED_ORDER_SQL})"""),
            {'ids':order_ids}).scalars().all()
        if previewed:
            raise HTTPException(409, detail={'code':'ORDERS_ALREADY_PREVIEWED',
                'message':'部分订单已生成预排，请查看排产记录或重新执行剩余订单',
                'orderIds':previewed})
    adoption_baseline = current_adoption_baseline(db)
    mes_reports = approved_mes_reports(db, order_ids)
    if mes_reports:
        adoption_baseline['mesScheduleReports'] = mes_reports_fingerprint(mes_reports)
    started = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    baseline = new_id('baseline'); run_id = new_id('run')
    version_no = f'CAND-{started:%Y%m%d%H%M}-{version_id.removeprefix("cand-")}'
    db.execute(text("insert into t_aps_run_algorithm_run (c_algorithm_run_id,c_run_type,c_schedule_version_id,c_data_baseline_id,c_rule_version_id,c_algorithm_mode,c_solver_status,c_created_by,d_start_time) values (:run,'schedule',:ver,:base,:rule,:mode,'solving',:by,:start)"), {'run':run_id,'ver':version_id,'base':baseline,'rule':rule_version_id,'mode':algorithm_mode,'by':created_by,'start':started})
    db.execute(text("insert into t_aps_version_schedule_version (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_algorithm_run_id,c_created_by) values (:id,:no,'candidate','candidate',:rule,:base,:run,:by)"), {'id':version_id,'no':version_no,'rule':rule_version_id,'base':baseline,'run':run_id,'by':created_by})
    save_adoption_baseline(db, version_id, adoption_baseline)
    operations=[]; order_count=0; conflicts=[]; grade_cache={}; order_snapshot=[]
    diagnostics = ConfigurationDiagnostics(db)
    binding_by_process = diagnostics.bindings
    order_policies = load_order_policies(db, order_ids)
    formal = _batch_formal_tasks(db, order_ids) if source_version_id else {}
    replaceable, retained = {}, set()
    max_lead = ((datetime.max.date() - started.date()).days - 2) * 1440
    for oid in order_ids:
        existing = formal.get(oid, ())
        order=db.execute(text(f"""select o.c_order_id,o.c_order_no,o.c_customer_id,o.c_product_id,o.c_route_id,o.c_route_code,
            o.c_specification,o.n_order_quantity,o.d_customer_due_time,material_gate.d_expected_arrival_time,material_gate.c_material_ready_status,
            o.c_customer_grade_snapshot,o.b_urgent,o.b_locked,o.b_source_excluded,o.c_order_status
            from t_ord_base_production_order o {purchase_material_gate_sql()} where o.c_order_id=:id"""), {'id':oid}).mappings().first()
        if not order:
            order_snapshot.append({'orderId':oid,'order':oid})
            conflicts.append({'orderId':oid,'code':'ORDER_NOT_FOUND','reason':'订单不存在'}); continue
        order_snapshot.append({
            'orderId': order['c_order_id'],
            'order': order.get('c_order_no') or order['c_order_id'],
            'customer': order.get('c_customer_id') or '—',
            'product': order.get('c_product_id') or '—',
            'quantity': float(order.get('n_order_quantity') or 0),
            'due': order.get('d_customer_due_time'),
            'routeId': (order_policies.get(oid) or {}).get('route') or order.get('c_route_id'),
            'routeCode': order.get('c_route_code'),
            'routeVariant': (order_policies.get(oid) or {}).get('variant'),
            'effectiveRouteId': (order_policies.get(oid) or {}).get('effectiveRoute'),
            'material': order['c_material_ready_status'],
        })
        state = order['c_order_status']
        if any(is_plan_paused(task) for task in existing):
            conflicts.append({'orderId':oid,'code':'ORDER_TASKS_PAUSED','reason':'本单有已暂停工序，请先在滚动计划中恢复'}); continue
        if (order['b_source_excluded'] or state in ('completed','cancelled','source_excluded')
                or (state in ('scheduled','dispatched','partially_dispatched','running') and not existing)):
            conflicts.append({'orderId':oid,'code':'ORDER_STATE_BLOCKED','reason':'订单当前状态不允许排产'}); continue
        if not order['b_locked'] and not existing:
            conflicts.append({'orderId':oid,'code':'ORDER_NOT_LOCKED','reason':'订单尚未锁定'}); continue
        if below_minimum_order_quantity(order['n_order_quantity']):
            conflicts.append({'orderId':oid,'reason':'订单数量小于500，不参与排程','code':'ORDER_QUANTITY_BELOW_MINIMUM'}); continue
        if not material_allows_schedule(order):
            conflicts.append({'orderId':oid,'code':'MATERIAL_NOT_READY','reason':'物料未齐套，采购预计到货已过期或无法覆盖缺口'}); continue
        customer_id=order.get('c_customer_id')
        if customer_id not in grade_cache:
            grade_cache[customer_id]=current_customer_grade(db,customer_id,order.get('c_customer_grade_snapshot'))
        processes = effective_order_steps(db, oid, order_policies.get(oid), materialize=True)
        if not processes:
            route_id = (order_policies.get(oid) or {}).get('route')
            issue = missing_route_issue(route_id, order['c_product_id'])
            conflicts.append({'orderId': oid, 'reason': issue['message'], 'code': issue['code'],
                              'editableRouteId': route_id})
            continue
        processes = [dict(row) for row in processes]
        path = ' → '.join(p.get('c_process_name') or p.get('c_process_code') or '' for p in processes)
        for process in processes:
            saved = process.get('saved_route') or {}
            process['duration_minutes'] = saved.get('routeStandardMinutes', process['n_standard_duration'])
            process['constraints'], process['commitment'] = process_policy(
                order_policies.get(oid), process.get('c_process_name'), process.get('c_process_code'), process.get('j_process_constraints'), saved)
        mes_progress = None
        if oid in mes_reports:
            if existing:
                mes_progress = next((task['j_schedule_details'].get('mesInProgress') for task in existing
                                     if (task.get('j_schedule_details') or {}).get('mesInProgress')), None)
            else:
                mes_progress, issues = mes_handoff(order, processes, order_policies.get(oid), mes_reports[oid], started, diagnostics)
                if issues:
                    conflicts.append({'orderId':oid,'orderNo':order['c_order_no'],'productId':order['c_product_id'],
                        'routeId':order_snapshot[-1]['routeId'],'routeVariant':order_snapshot[-1]['routeVariant'],
                        'code':issues[0]['code'],'reason':issues[0]['message'],
                        'configIssues':[{**issue,'rerunRequired':False} for issue in issues]})
                    continue
        protected_by_step = defaultdict(list)
        for task in existing:
            if task['protected'] and task['c_task_status'] != 'cancelled':
                protected_by_step[task['c_order_process_id']].append(task)
        release_at = order.get('d_expected_arrival_time')
        route_handoff_at = None
        if mes_progress:
            order_snapshot[-1]['mesInProgress'] = mes_progress
            processes = [step for step in processes if step['n_sequence_no']>mes_progress['sequence']]
            route_handoff_at = datetime.fromisoformat(mes_progress['estimatedFinishAt'])
            release_at = max(release_at, route_handoff_at) if release_at else route_handoff_at
        order_operation_start = len(operations)
        order_issues = []
        for process in processes:
            if process.get('plan_quantity_issue'):
                order_issues.append({'processId':process['c_process_id'],'processCode':process['c_process_code'],
                                     'processName':process['c_process_name'],'code':'OPERATION_QUANTITY_UNRESOLVED',
                                     'message':process['plan_quantity_issue']})
                continue
            planned=float(process['n_planned_quantity'] or order['n_order_quantity'] or 0)
            progress=db.execute(text('''select coalesce(sum(e.n_report_quantity),0) as actual_quantity,count(*) as report_event_count,
                coalesce(max(e.d_event_time) filter (where e.c_event_type='completed'),max(e.d_event_time)) as completed_at
                from t_mes_actual_execution e left join t_aps_task_schedule_task t on t.c_task_id=e.c_task_id
                where coalesce(e.c_order_id,t.c_order_id)=:order
                  and coalesce(e.c_order_process_id,t.c_order_process_id)=:process
                  and e.c_event_type in ('report','completed')'''),{'order':oid,'process':process['c_order_process_id']}).mappings().one()
            remaining=remaining_to_schedule(planned,progress['actual_quantity'],progress['report_event_count'])
            covered = protected_by_step[process['c_order_process_id']]
            if covered:
                remaining = min(remaining, max(0, planned - sum(float(t['n_plan_quantity']) for t in covered)))
            fact = process['commitment']
            received_at = fact['returnedAt'] if fact and fact['status'] in RECEIVED else None
            if remaining <= 0:
                known_ends = [at for at in (progress.get('completed_at'), received_at, route_handoff_at) if at]
                route_handoff_at = max(known_ends, default=None)
                continue
            if fact and covered and not received_at:
                reserved = sum(float(task['n_plan_quantity']) for task in covered if task['outsourced'])
                fact = {**fact, 'quantity':max(0, fact['quantity']-reserved)}
            parts = committed_parts(remaining, process['constraints'], fact)
            for part_index, (remaining, constraints) in enumerate(parts):
                rule = constraints.get('outsourceRule') or {}
                lot, error = assess_outsource(rule, {'process_code':process['c_process_code']}, remaining, max_lead)
                if not lot or rule.get('mode') == '可委外':
                    if error and rule.get('mode') != '可委外':
                        context = {'processId':process.get('c_process_id'),'processCode':process['c_process_code'],
                                   'processName':process['c_process_name']}
                        order_issues.append({**context,'code':error[0],'message':error[1],
                                             'targets':[process_target(context, 'outsource')]})
                        continue
                    issues, tool_issues = diagnostics.process_issues(process, order, constraints, process.get('duration_minutes'))
                    blocking = [issue for issue in [*issues, *tool_issues] if issue.get('required', True)]
                    if blocking:
                        order_issues.extend(blocking)
                        continue
                setup_minutes=max(0,int(sum(float(constraints.get(key) or 0) for key in ('changeoverMinutes','setupMinutes','trialMinutes','cleaningMinutes','changeMoldMinutes','lineClearMinutes'))))
                standard_duration=process.get('duration_minutes')
                run_duration=duration_for_quantity(standard_duration, constraints, remaining, planned)
                bindings = binding_by_process.get(process.get('c_process_code'), [])
                resource_duration_minutes,resource_setup_minutes = device_times(bindings, remaining, constraints)
                if resource_duration_minutes and not run_duration:
                    constraints = {**constraints, 'taktResources': list(resource_duration_minutes)}
                    run_duration = min(resource_duration_minutes.values())
                if run_duration <= 0 and rule.get('mode') == '必须委外':
                    constraints = {**constraints, 'inhouseUnavailable': True}
                elif run_duration <= 0:
                    # The route gate above normally catches this. Keep the guard
                    # here as well because generated route structures can be
                    # malformed independently of the process-master row.
                    context = {'processId':process.get('c_process_id'),'processCode':process['c_process_code'],
                               'processName':process['c_process_name']}
                    order_issues.append({**context,'code':'ROUTE_DURATION_MISSING','message':'工序缺少有效标准工时',
                                         'targets':[process_target(context, 'takt')]})
                    continue
                # Preparation is reserved once by the machine's actual adjacency
                # in the shared solver; processing duration must not include it.
                effective_duration=run_duration
                snapshot = route_snapshot(order_policies.get(oid), process['constraints'], standard_duration, path)
                if mes_progress:
                    snapshot['mesInProgress'] = mes_progress
                operations.append({'task_id':f'{oid}:{process["c_order_process_id"]}:{part_index}','order_id':oid,'product_id':order['c_product_id'],'specification':order.get('c_specification'),'order_due':order['d_customer_due_time'],'expected_arrival_time':release_at,'customer_grade':grade_cache[customer_id],'urgent':bool(order['b_urgent']),'process_id':process['c_order_process_id'],'process_code':process.get('c_process_code'),'process_name':process.get('c_process_name'),'sequence':process['n_sequence_no'],'duration':effective_duration,'run_duration':run_duration,'quantity':remaining,'setup_minutes':setup_minutes,'resource_candidates':constraints.get('resourceCandidates') or [],'resource_duration_minutes':resource_duration_minutes,'resource_setup_minutes':resource_setup_minutes,
                    'resource_changeover_minutes':device_changeovers(bindings),'constraints':constraints,
                    'route_handoff_at':route_handoff_at,
                                   'route_snapshot':snapshot})
            if received_at:
                release_at = max(release_at, received_at) if release_at else received_at
            route_handoff_at = received_at
        if order_issues:
            del operations[order_operation_start:]
            context = {'orderId':oid,'orderNo':order['c_order_no'],'productId':order['c_product_id'],
                       'routeId':order_snapshot[-1]['routeId'],'routeVariant':order_snapshot[-1]['routeVariant']}
            first = order_issues[0]
            conflicts.append({**context,'code':first['code'],'reason':first['message'],
                              'configIssues':[{**issue,'rerunRequired':False} for issue in order_issues]})
            continue
        if len(operations) == order_operation_start and existing:
            retained.add(oid)
        replaceable[oid] = [task['c_task_id'] for task in existing if not task['protected']]
        order_count+=1

    resource_rows=db.execute(text("select c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_timezone,j_capability_data from t_res_base_resource where b_enabled=true and c_resource_status='available' and c_workshop_code is not null order by c_resource_code")).mappings().all()
    if require_ready and conflicts:
        attach_run_issues(db, [issue for issue in conflicts if not issue.get('configIssues')],
                          operations, order_snapshot, resource_rows, [])
        raise HTTPException(409, detail={'code':'SCHEDULE_INPUT_NOT_READY',
            'message':'所选订单有排产条件待处理','orderIds':order_ids,'conflicts':conflicts})
    # 主排程从这里统一进入共享 CP-SAT 服务。
    return _run_schedule_unified(
        db, order_ids=order_ids, rule_version_id=rule_version_id,
        created_by=created_by, started=started, baseline=baseline,
        run_id=run_id, version_id=version_id, version_no=version_no,
        operations=operations, resource_rows=resource_rows, require_ready=require_ready,
        order_count=order_count, order_snapshot=order_snapshot,
        conflicts=conflicts, batch_id=batch_id, source_version_id=source_version_id,
        replaceable=replaceable, retained=retained, rule_snapshot=active_rule['j_rule_snapshot'],
    )
