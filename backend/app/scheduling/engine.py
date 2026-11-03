from app.services.order_quantity import below_minimum_order_quantity
from app.services.execution_completion import remaining_to_schedule
from app.services.workshop_binding import process_workshops
from datetime import datetime, timedelta, timezone
import json
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.services.ids import new_id
from app.services.customer_grade import current_customer_grade
from app.scheduling.work_details import save_schedule_details
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import UnifiedCPSATSolver


def _run_schedule_unified(db, *, order_ids, rule_version_id, created_by, started,
                          baseline, run_id, version_id, version_no, operations,
                          resource_rows, order_count, conflicts):
    """Persist a primary result produced by the shared CP-SAT contract.

    Database/version handling stays here; variable construction and hard
    constraints live exclusively in ``UnifiedCPSATSolver``.
    """
    # Rejected orders must retain their existing formal occupancy/tasks when
    # another eligible order in the same request is scheduled.
    order_ids = sorted({operation['order_id'] for operation in operations})
    # Keep customer priority in the snapshot so every scenario receives the
    # same deterministic ordering metadata, while the solver still optimizes
    # the complete feasible set globally.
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
                'process_code': operation.get('process_code'),
                'process_name': operation.get('process_name'),
                'sequence': operation.get('sequence') or 0,
                'customer_grade': operation.get('customer_grade') or 'C',
                'urgent': bool(operation.get('urgent')),
            },
        })
    # The planning window must cover working-calendar capacity, not only twice
    # the raw task minutes.  With split shifts and setup time, a large order
    # can legitimately span several calendar days; a short horizon made the
    # solver report infeasible before it could reach the next available shift.
    planning_minutes = sum(max(1, int(item.get('duration') or 1)) for item in operations)
    release_minutes = max([0] + [max(0, (item['earliest_start'] - started).total_seconds() / 60) for item in normalized if item.get('earliest_start')])
    planning_horizon = max(14 * 1440, planning_minutes * 4, int(release_minutes) + 1 + max(1440, planning_minutes * 4))
    formal_occupancy = db.execute(text("""
        select t.c_task_id,t.c_order_id,t.c_resource_id,t.d_plan_start_time,t.d_plan_end_time
        from t_aps_task_schedule_task t
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        where v.c_schedule_status='formal'
          and t.d_plan_end_time>:started
          and t.d_plan_start_time<:until
    """), {'started': started, 'until': started + timedelta(minutes=planning_horizon)}).mappings().all()
    # A reschedule replaces the selected orders' previous formal tasks.  Keep
    # other formal work as fixed occupancy, but do not let an order conflict
    # with its own prior version and make the new run appear infeasible.
    formal_occupancy = [row for row in formal_occupancy if row.get('c_order_id') not in set(order_ids)]
    snapshot = build_planning_snapshot(
        process_workshops=process_workshops(db),
        data_baseline_id=baseline,
        rule_version_id=rule_version_id,
        tasks=normalized,
        resources=resource_rows,
        formal_occupancy=formal_occupancy,
        allow_empty=True,
    )
    db.execute(text("update t_aps_run_algorithm_run set j_input_summary=cast(:summary as jsonb) where c_algorithm_run_id=:run"), {
        'run': run_id,
        'summary': json.dumps({'scenario': 'primary', 'snapshotId': snapshot.snapshot_id,
                               'taskCount': len(snapshot.tasks)}, ensure_ascii=False),
    })
    horizon=planning_horizon
    result = UnifiedCPSATSolver(db, started, horizon, max_time_seconds=60, workers=8).solve(snapshot, scenario_policy('primary'))
    solver_status=result.status
    # CP-SAT treats an empty model as feasible. A selected order with no
    # executable operations is a data failure, so it must remain infeasible
    # and must never be presented as a successful empty schedule.
    if not operations and conflicts:
        solver_status = 'infeasible'
    task_count=0
    scheduled_order_ids=set()
    objective=result.objective_value
    conflicts.extend(result.conflicts)
    if solver_status in ('optimal', 'feasible', 'timeout_with_solution'):
        operation_by_id={item['task_id']: item for item in operations}
        for item in result.tasks:
            operation=operation_by_id.get(item['task_id'], {})
            persisted_task_id = new_id('task')
            db.execute(text('''insert into t_aps_task_schedule_task
                (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,
                 d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status)
                values (:task,:version,:order,:process,:resource,:start,:end,:qty,'planned')'''), {
                'task': persisted_task_id, 'version': version_id,
                'order': item['order_id'], 'process': item['process_id'],
                'resource': item['resource_id'], 'start': item['start'], 'end': item['end'],
                'qty': operation.get('quantity') or item.get('quantity') or 0,
            })
            save_schedule_details(db, persisted_task_id, item)
            task_count += 1
            scheduled_order_ids.add(item['order_id'])
    elif not conflicts:
        conflicts.append({'code': 'HARD_CONSTRAINT_INFEASIBLE', 'reason': '统一 CP-SAT 模型无可行解'})

    if solver_status in ('optimal', 'feasible', 'timeout_with_solution') and task_count:
        db.execute(text("update t_ord_base_production_order set c_order_status='scheduling',d_update_time=now() where c_order_id = any(:ids)"), {'ids': list(scheduled_order_ids)})
        # Candidate versions carry unaffected formal work exactly once.
        db.execute(text("""insert into t_aps_task_schedule_task
            (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,
             d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            select :prefix||right(t.c_task_id,32),:version,t.c_order_id,t.c_order_process_id,
                   t.c_resource_id,t.d_plan_start_time,t.d_plan_end_time,t.n_plan_quantity,
                   t.c_task_status,t.c_freeze_reason,t.b_frozen,t.n_expected_version,t.j_schedule_details
            from t_aps_task_schedule_task t
            join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
            where v.c_schedule_status='formal'
              and (not (t.c_order_id = any(:ids))
                   or t.c_task_status in ('completed','in_progress','dispatched')
                   or t.b_frozen=true)"""), {
            'prefix': new_id('carry')[:16], 'version': version_id, 'ids': order_ids,
        })

    for task in db.execute(text('''select t.c_task_id,t.c_order_id,t.c_order_process_id,t.d_plan_end_time,o.d_customer_due_time
        from t_aps_task_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        where t.c_schedule_version_id=:version'''), {'version': version_id}).mappings().all():
        if task['d_customer_due_time'] and task['d_plan_end_time'] > task['d_customer_due_time']:
            planned_end = task['d_plan_end_time'].isoformat()
            due_time = task['d_customer_due_time'].isoformat()
            reason_text = f"计划完工时间 {planned_end} 超过客户交期 {due_time}"
            db.execute(text("""insert into t_aps_risk_schedule_risk
                (c_risk_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_id,c_risk_level,c_risk_type,c_reason_code,j_impact_data)
                values (:risk,:version,:order,:process,:task,'高','交期风险','DUE_LATE',cast(:impact as jsonb))"""), {
                'risk': new_id('risk'), 'version': version_id, 'order': task['c_order_id'],
                'process': task['c_order_process_id'], 'task': task['c_task_id'],
                'impact': json.dumps({'reasonCode': 'DUE_LATE', 'reasonText': reason_text,
                                      'dueTime': due_time, 'plannedEnd': planned_end}, ensure_ascii=False),
            })
    for conflict in conflicts:
        conflict_reason = conflict.get('reason') or conflict.get('message') or '排程约束未满足，任务无法按当前资源和日历执行'
        db.execute(text("""insert into t_aps_risk_schedule_risk
            (c_risk_id,c_schedule_version_id,c_risk_level,c_risk_type,c_reason_code,j_impact_data)
            values (:risk,:version,'高','排程冲突','SCHEDULE_CONFLICT',cast(:impact as jsonb))"""), {
            'risk': new_id('risk'), 'version': version_id,
            'impact': json.dumps({**conflict, 'reasonCode': 'SCHEDULE_CONFLICT', 'reasonText': conflict_reason}, ensure_ascii=False, default=str),
        })
    finished=datetime.now(timezone.utc)
    db.execute(text("""update t_aps_run_algorithm_run set c_solver_status=:status,
        n_solve_time_ms=:ms,n_objective_value=:objective,j_output_summary=cast(:summary as jsonb),
        j_conflict_summary=cast(:conflicts as jsonb),d_end_time=:end
        where c_algorithm_run_id=:run"""), {
        'status': solver_status, 'ms': int((finished-started).total_seconds()*1000),
        'objective': objective,
        'summary': json.dumps({'taskCount': task_count, 'orderCount': order_count,
                               'solverStatus': solver_status,
                               'algorithmPipeline': ['UNIFIED_CPSAT']}, ensure_ascii=False),
        'conflicts': json.dumps(conflicts, ensure_ascii=False, default=str),
        'end': finished, 'run': run_id,
    })
    db.commit()
    return {'scheduleVersionId': version_id, 'scheduleVersionNo': version_no,
            'algorithmRunId': run_id, 'solverStatus': solver_status,
            'taskCount': task_count, 'conflicts': conflicts,
            'algorithmPipeline': ['UNIFIED_CPSAT']}


def run_schedule(db: Session, order_ids: list[str], rule_version_id: str, algorithm_mode: str, created_by: str) -> dict:
    # Plan on whole-minute boundaries.  Keeping wall-clock seconds in the
    # solver origin turns an 08:00 calendar boundary into values such as
    # 07:59:49 in persisted task timestamps.
    started = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    baseline = new_id('baseline'); run_id = new_id('run'); version_id = new_id('cand')
    version_no = 'CAND-' + started.strftime('%Y%m%d%H%M%S%f')[:-3]
    db.execute(text("insert into t_aps_run_algorithm_run (c_algorithm_run_id,c_run_type,c_schedule_version_id,c_data_baseline_id,c_rule_version_id,c_algorithm_mode,c_solver_status,c_created_by,d_start_time) values (:run,'schedule',:ver,:base,:rule,:mode,'solving',:by,:start)"), {'run':run_id,'ver':version_id,'base':baseline,'rule':rule_version_id,'mode':algorithm_mode,'by':created_by,'start':started})
    db.execute(text("insert into t_aps_version_schedule_version (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_algorithm_run_id,c_created_by) values (:id,:no,'candidate','candidate',:rule,:base,:run,:by)"), {'id':version_id,'no':version_no,'rule':rule_version_id,'base':baseline,'run':run_id,'by':created_by})
    operations=[]; order_count=0; conflicts=[]; grade_cache={}
    def transition_minutes(previous, current, resource_code=None):
        return resolve_transition_minutes(db, previous, current, resource_code)[0]
    for oid in order_ids:
        # 只有计划池中已锁定且未进入执行链路的订单可以进入本次排程。
        order=db.execute(text("select c_order_id,c_customer_id,c_product_id,c_route_id,c_route_code,n_order_quantity,d_customer_due_time,d_expected_arrival_time,c_material_ready_status,c_customer_grade_snapshot,b_urgent from t_ord_base_production_order where c_order_id=:id and b_locked=true and c_order_status not in ('scheduled','dispatched','completed','source_excluded')"), {'id':oid}).mappings().first()
        if not order:
            conflicts.append({'orderId':oid,'reason':'订单不存在、未锁定或已进入执行链路'}); continue
        if below_minimum_order_quantity(order['n_order_quantity']):
            conflicts.append({'orderId':oid,'reason':'订单数量小于500，不参与排程','code':'ORDER_QUANTITY_BELOW_MINIMUM'}); continue
        customer_id=order.get('c_customer_id')
        if customer_id not in grade_cache:
            grade_cache[customer_id]=current_customer_grade(db,customer_id,order.get('c_customer_grade_snapshot'))
        if order['c_material_ready_status'] not in ('READY','齐套','已齐套'):
            conflicts.append({'orderId':oid,'reason':'物料未齐套，默认阻断排程'}); continue
        processes=db.execute(text('''select op.c_order_process_id,op.c_process_id,op.n_sequence_no,op.n_planned_quantity,
            p.n_standard_duration as duration_minutes,p.c_process_code,p.c_process_name,
            coalesce(p.j_process_constraints,'{}'::jsonb) as constraints
            from t_ord_route_order_process op left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where op.c_order_id=:id order by op.n_sequence_no'''), {'id':oid}).mappings().all()
        if not processes:
            # 没有订单级路线时读取产品标准路线，沿完整工序链构造排程工序；
            # 只有产品也没有标准路线时才生成明确的默认工序并记录数据缺口。
            if order.get('c_route_id'):
                route=db.execute(text("select c_route_id,j_route_data from t_mst_route_process_route where c_route_status='active' and c_route_id=:route_id order by c_route_version desc limit 1"), {'route_id':order['c_route_id']}).mappings().first()
            else:
                route=db.execute(text("select c_route_id,j_route_data from t_mst_route_process_route where c_route_status='active' and (c_product_id=:product or c_route_code=:route_code) order by c_route_version desc limit 1"), {'product':order['c_product_id'],'route_code':order.get('c_route_code') or ''}).mappings().first()
            structure=((route or {}).get('j_route_data') or {}).get('structure', []) if route else []
            master_steps=db.execute(text("select c_process_id,c_process_code,c_process_name,n_sequence_no,n_standard_duration,j_process_constraints from t_mst_route_process where c_route_id=:route order by n_sequence_no"), {'route':(route or {}).get('c_route_id')}).mappings().all() if route else []
            if master_steps:
                processes=[{'c_order_process_id':new_id('op'),'c_process_id':step['c_process_id'],'n_sequence_no':step['n_sequence_no'],'n_planned_quantity':order['n_order_quantity'],'duration_minutes':step['n_standard_duration'],'c_process_code':step.get('c_process_code'),'c_process_name':step.get('c_process_name'),'constraints':step['j_process_constraints'] or {}} for step in master_steps]
            else:
                processes=[{'c_order_process_id':new_id('op'),'c_process_id':(step.get('processId') if isinstance(step,dict) else step),'n_sequence_no':index+1,'n_planned_quantity':order['n_order_quantity'],'duration_minutes':(step.get('standardDuration') if isinstance(step,dict) else None),'c_process_code':(step.get('processCode') if isinstance(step,dict) else None),'c_process_name':(step.get('processName') if isinstance(step,dict) else step),'constraints':(step.get('constraints',{}) if isinstance(step,dict) else {})} for index,step in enumerate(structure)]
            if route and processes:
                for generated in processes:
                    db.execute(text("insert into t_ord_route_order_process(c_order_process_id,c_order_id,c_route_id,c_process_id,n_sequence_no,c_process_status,n_planned_quantity) values (:id,:order,:route,:process,:seq,'pending',:qty)"), {'id':generated['c_order_process_id'],'order':oid,'route':route['c_route_id'],'process':generated['c_process_id'],'seq':generated['n_sequence_no'],'qty':generated['n_planned_quantity']})
            if not processes:
                conflicts.append({'orderId':oid,'reason':'没有完整工艺路线，拒绝使用默认工序排程','code':'ROUTE_DATA_MISSING'}); continue
        invalid_processes=[p for p in processes if p.get('duration_minutes') is None or float(p.get('duration_minutes') or 0)<=0]
        if invalid_processes:
            missing_labels=[f"{p.get('c_process_name') or p.get('c_process_code') or p.get('c_order_process_id')}（{p.get('c_process_code') or '无编码'}）" for p in invalid_processes]
            conflicts.append({'orderId':oid,'reason':f"工艺路线缺少有效标准工时：{'、'.join(missing_labels)}；拒绝使用默认工时排程",'code':'ROUTE_DURATION_MISSING','processIds':[p.get('c_order_process_id') for p in invalid_processes],'missingProcesses':[{'processId':p.get('c_order_process_id'),'processCode':p.get('c_process_code'),'processName':p.get('c_process_name')} for p in invalid_processes]}); continue
        for process in processes:
            planned=float(process['n_planned_quantity'] or order['n_order_quantity'] or 0)
            progress=db.execute(text('''select coalesce(sum(e.n_report_quantity),0) as actual_quantity,count(*) as report_event_count
                from t_mes_actual_execution e left join t_aps_task_schedule_task t on t.c_task_id=e.c_task_id
                where coalesce(e.c_order_id,t.c_order_id)=:order
                  and coalesce(e.c_order_process_id,t.c_order_process_id)=:process
                  and e.c_event_type in ('report','completed')'''),{'order':oid,'process':process['c_order_process_id']}).mappings().one()
            remaining=remaining_to_schedule(planned,progress['actual_quantity'],progress['report_event_count'])
            if remaining <= 0: continue
            ratio=min(1.0,remaining/max(1.0,planned))
            constraints=process['constraints'] or {}
            setup_minutes=max(0,int(sum(float(constraints.get(key) or 0) for key in ('changeoverMinutes','setupMinutes','trialMinutes','cleaningMinutes','changeMoldMinutes','lineClearMinutes'))))
            run_duration=max(1,int(float(process['duration_minutes'] or 0)*ratio))
            # Preparation is reserved once by the machine's actual adjacency
            # in the shared solver; processing duration must not include it.
            effective_duration=run_duration
            operations.append({'task_id':f'{oid}:{process["c_order_process_id"]}','order_id':oid,'product_id':order['c_product_id'],'order_due':order['d_customer_due_time'],'expected_arrival_time':order.get('d_expected_arrival_time'),'customer_grade':grade_cache[customer_id],'urgent':bool(order['b_urgent']),'process_id':process['c_order_process_id'],'process_code':process.get('c_process_code'),'process_name':process.get('c_process_name'),'sequence':process['n_sequence_no'],'duration':effective_duration,'run_duration':run_duration,'quantity':remaining,'setup_minutes':setup_minutes,'resource_candidates':constraints.get('resourceCandidates') or [],'constraints':constraints})
        # 排程成功前不改变订单状态；失败时订单必须继续留在原计划池状态。
        order_count+=1

    resource_rows=db.execute(text("select c_resource_id,c_resource_code,c_workshop_code,c_timezone,j_capability_data from t_res_base_resource where b_enabled=true and c_resource_status='available' and c_workshop_code is not null order by c_resource_code")).mappings().all()
    resources=[row['c_resource_id'] for row in resource_rows]
    # 主排程从这里统一进入共享 CP-SAT 服务。
    return _run_schedule_unified(
        db, order_ids=order_ids, rule_version_id=rule_version_id,
        created_by=created_by, started=started, baseline=baseline,
        run_id=run_id, version_id=version_id, version_no=version_no,
        operations=operations, resource_rows=resource_rows,
        order_count=order_count,
        conflicts=conflicts,
    )
