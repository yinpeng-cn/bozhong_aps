from app.services.order_quantity import below_minimum_order_quantity
from app.services.execution_completion import remaining_to_schedule
from app.services.workshop_binding import process_workshops
from datetime import datetime, timedelta, timezone
import json
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.services.ids import new_id
from app.services.adoption_baseline import current_adoption_baseline, save_adoption_baseline, lock_plan_writer
from app.services.customer_grade import current_customer_grade
from app.scheduling.outsource_inputs import route_snapshot, effective_order_steps, load_order_policies, process_policy, outside_allowed, committed_parts, RECEIVED, device_times
from app.scheduling.work_details import schedule_details
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import UnifiedCPSATSolver
from app.services.duration import duration_for_quantity


def _run_schedule_unified(db, *, order_ids, rule_version_id, created_by, started,
                          baseline, run_id, version_id, version_no, operations,
                          resource_rows, order_count, conflicts,
                          order_snapshot=None):
    """Persist a primary result produced by the shared CP-SAT contract.

    Database/version handling stays here; variable construction and hard
    constraints live exclusively in ``UnifiedCPSATSolver``.
    """
    # Rejected orders must retain their existing formal occupancy/tasks when
    # another eligible order in the same request is scheduled.
    requested_order_ids = list(order_ids)
    order_ids = sorted({operation['order_id'] for operation in operations})
    # Keep customer priority in the snapshot so every scenario receives the
    # same deterministic ordering metadata, while the solver still optimizes
    # the complete feasible set globally.
    # Changing a variant or reordering its operations can replace every order-
    # process ID. Repreparation follows the rescheduled order, including its new steps.
    previously_planned = set(db.execute(text('''select distinct c_order_id from t_aps_task_schedule_task
        where c_order_id=any(:orders) and c_schedule_version_id<>:version and c_task_status<>'cancelled' '''),
        {'orders':order_ids, 'version':version_id}).scalars())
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
                'reprepare_tooling': operation['order_id'] in previously_planned,
                'specification': operation.get('specification'),
                'process_code': operation.get('process_code'),
                'process_name': operation.get('process_name'),
                'sequence': operation.get('sequence') or 0,
                'customer_grade': operation.get('customer_grade') or 'C',
                'urgent': bool(operation.get('urgent')),
                'resource_duration_minutes': operation.get('resource_duration_minutes') or {},
                'resource_setup_minutes': operation.get('resource_setup_minutes') or {},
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
        select t.*,op.n_sequence_no,o.c_product_id,p.c_process_code,p.j_process_constraints
        from t_aps_task_schedule_task t
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        where v.c_schedule_status='formal'
          and ((t.j_schedule_details->>'processingMode'='outsource' and
                (t.d_plan_end_time at time zone 'Asia/Shanghai')::date >= (cast(:started as timestamptz) at time zone 'Asia/Shanghai')::date)
               or t.d_plan_end_time>:started or t.c_task_id in (select distinct on (ft.c_resource_id) ft.c_task_id from t_aps_task_schedule_task ft join t_aps_version_schedule_version fv on fv.c_schedule_version_id=ft.c_schedule_version_id where fv.c_schedule_status='formal' and ft.d_plan_end_time<=:started order by ft.c_resource_id,ft.d_plan_end_time desc))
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
    input_summary = {
        'scenario': 'primary',
        'snapshotId': snapshot.snapshot_id,
        'taskCount': len(snapshot.tasks),
        'orderCount': order_count,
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
                 d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,j_schedule_details)
                values (:task,:version,:order,:process,:resource,:start,:end,:qty,'planned',cast(:details as jsonb))'''), {
                'task': persisted_task_id, 'version': version_id,
                'order': item['order_id'], 'process': item['process_id'],
                'resource': item['resource_id'], 'start': item['start'], 'end': item['end'],
                'details': json.dumps(schedule_details(item)),
                'qty': operation.get('quantity') or item.get('quantity') or 0,
            })
            task_count += 1
            scheduled_order_ids.add(item['order_id'])
    elif not conflicts:
        conflicts.append({'code': 'HARD_CONSTRAINT_INFEASIBLE', 'reason': '统一 CP-SAT 模型无可行解'})

    if solver_status in ('optimal', 'feasible', 'timeout_with_solution') and task_count:
        db.execute(text("update t_ord_base_production_order set c_order_status='scheduling',d_update_time=now() where c_order_id = any(:ids) and c_order_status not in ('scheduled','dispatched','partially_dispatched','running','completed','cancelled')"), {'ids': list(scheduled_order_ids)})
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
    output_summary = {'taskCount': task_count, 'orderCount': order_count,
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
            'taskCount': task_count, 'conflicts': conflicts, 'warnings':result.warnings,
            'algorithmPipeline': ['UNIFIED_CPSAT']}


def run_schedule(db: Session, order_ids: list[str], rule_version_id: str, algorithm_mode: str, created_by: str) -> dict:
    # Plan on whole-minute boundaries.  Keeping wall-clock seconds in the
    # solver origin turns an 08:00 calendar boundary into values such as
    # 07:59:49 in persisted task timestamps.
    lock_plan_writer(db)
    order_ids = list(dict.fromkeys(order_ids))
    # Two concurrent runs may select the same orders in opposite UI order.
    # Lock their order routes consistently before materializing any steps.
    db.execute(text("""select c_order_id from t_ord_base_production_order where c_order_id=any(:ids)
        order by c_order_id for update"""), {'ids':order_ids}).all()
    adoption_baseline = current_adoption_baseline(db)
    started = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    baseline = new_id('baseline'); run_id = new_id('run'); version_id = new_id('cand')
    version_no = f'CAND-{started:%Y%m%d%H%M}-{version_id.removeprefix("cand-")}'
    db.execute(text("insert into t_aps_run_algorithm_run (c_algorithm_run_id,c_run_type,c_schedule_version_id,c_data_baseline_id,c_rule_version_id,c_algorithm_mode,c_solver_status,c_created_by,d_start_time) values (:run,'schedule',:ver,:base,:rule,:mode,'solving',:by,:start)"), {'run':run_id,'ver':version_id,'base':baseline,'rule':rule_version_id,'mode':algorithm_mode,'by':created_by,'start':started})
    db.execute(text("insert into t_aps_version_schedule_version (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_algorithm_run_id,c_created_by) values (:id,:no,'candidate','candidate',:rule,:base,:run,:by)"), {'id':version_id,'no':version_no,'rule':rule_version_id,'base':baseline,'run':run_id,'by':created_by})
    save_adoption_baseline(db, version_id, adoption_baseline)
    operations=[]; order_count=0; conflicts=[]; grade_cache={}; order_snapshot=[]
    binding_rows=db.execute(text('''select b.c_resource_id,r.c_resource_code,p.c_process_code,
        b.n_standard_takt,b.c_takt_unit,b.n_setup_minutes
        from t_res_process_binding b join t_res_base_resource r on r.c_resource_id=b.c_resource_id
        join t_mst_local_process p on p.c_process_id=b.c_process_id
        where b.c_status='active' and r.b_enabled=true and r.c_resource_status='available' ''')).mappings().all()
    binding_by_process={}
    for binding in binding_rows:
        binding_by_process.setdefault(str(binding['c_process_code']),[]).append(binding)
    order_policies = load_order_policies(db, order_ids)
    for oid in order_ids:
        # 只有计划池中已锁定且未进入执行链路的订单可以进入本次排程。
        order=db.execute(text("select c_order_id,c_customer_id,c_product_id,c_route_id,c_route_code,c_specification,n_order_quantity,d_customer_due_time,d_expected_arrival_time,c_material_ready_status,c_customer_grade_snapshot,b_urgent from t_ord_base_production_order where c_order_id=:id and b_locked=true and b_source_excluded=false and c_order_status not in ('scheduled','dispatched','partially_dispatched','running','completed','cancelled','source_excluded')"), {'id':oid}).mappings().first()
        if not order:
            conflicts.append({'orderId':oid,'reason':'订单不存在、未锁定或已进入执行链路'}); continue
        if below_minimum_order_quantity(order['n_order_quantity']):
            conflicts.append({'orderId':oid,'reason':'订单数量小于500，不参与排程','code':'ORDER_QUANTITY_BELOW_MINIMUM'}); continue
        customer_id=order.get('c_customer_id')
        if customer_id not in grade_cache:
            grade_cache[customer_id]=current_customer_grade(db,customer_id,order.get('c_customer_grade_snapshot'))
        if order['c_material_ready_status'] not in ('READY','齐套','已齐套'):
            conflicts.append({'orderId':oid,'reason':'物料未齐套，默认阻断排程'}); continue
        order_snapshot.append({
            'orderId': order['c_order_id'],
            'order': order.get('c_order_no') or order['c_order_id'],
            'customer': order.get('c_customer_id') or '—',
            'product': order.get('c_product_id') or '—',
            'quantity': float(order.get('n_order_quantity') or 0),
            'due': order.get('d_customer_due_time'),
            'routeId': order.get('c_route_id'),
            'routeCode': order.get('c_route_code'),
            'routeVariant': (order_policies.get(oid) or {}).get('variant'),
            'effectiveRouteId': (order_policies.get(oid) or {}).get('effectiveRoute'),
        })
        processes = effective_order_steps(db, oid, order_policies.get(oid), materialize=True)
        if not processes:
            conflicts.append({'orderId':oid,'reason':'没有完整的生效工艺路线，无法排产','code':'ROUTE_DATA_MISSING'})
            continue
        processes = [dict(row) for row in processes]
        path = ' → '.join(p.get('c_process_name') or p.get('c_process_code') or '' for p in processes)
        for process in processes:
            saved = process.get('saved_route') or {}
            process['duration_minutes'] = saved.get('routeStandardMinutes', process['n_standard_duration'])
            process['constraints'], process['commitment'] = process_policy(
                order_policies.get(oid), process.get('c_process_name'), process.get('c_process_code'), process.get('j_process_constraints'), saved)
        invalid_processes=[p for p in processes if (p.get('duration_minutes') is None or float(p.get('duration_minutes') or 0)<=0)
                           and not p['constraints'].get('ratePerHour')
                           and not (outside_allowed(p['constraints']) or p['commitment'])
                           and not any(row.get('n_standard_takt') not in (None,'') and float(row.get('n_standard_takt') or 0)>0
                                       for row in binding_by_process.get(str(p.get('c_process_code') or ''),[]))]
        if invalid_processes:
            missing_labels=[f"{p.get('c_process_name') or p.get('c_process_code') or p.get('c_order_process_id')}（{p.get('c_process_code') or '无编码'}）" for p in invalid_processes]
            conflicts.append({'orderId':oid,'reason':f"工艺路线缺少有效标准工时：{'、'.join(missing_labels)}；拒绝使用默认工时排程",'code':'ROUTE_DURATION_MISSING','processIds':[p.get('c_order_process_id') for p in invalid_processes],'missingProcesses':[{'processId':p.get('c_order_process_id'),'processCode':p.get('c_process_code'),'processName':p.get('c_process_name')} for p in invalid_processes]}); continue
        release_at = order.get('d_expected_arrival_time')
        order_operation_start = len(operations)
        for process in processes:
            planned=float(process['n_planned_quantity'] or order['n_order_quantity'] or 0)
            progress=db.execute(text('''select coalesce(sum(e.n_report_quantity),0) as actual_quantity,count(*) as report_event_count
                from t_mes_actual_execution e left join t_aps_task_schedule_task t on t.c_task_id=e.c_task_id
                where coalesce(e.c_order_id,t.c_order_id)=:order
                  and coalesce(e.c_order_process_id,t.c_order_process_id)=:process
                  and e.c_event_type in ('report','completed')'''),{'order':oid,'process':process['c_order_process_id']}).mappings().one()
            remaining=remaining_to_schedule(planned,progress['actual_quantity'],progress['report_event_count'])
            if remaining <= 0: continue
            fact = process['commitment']
            parts = committed_parts(remaining, process['constraints'], fact)
            for part_index, (remaining, constraints) in enumerate(parts):
                setup_minutes=max(0,int(sum(float(constraints.get(key) or 0) for key in ('changeoverMinutes','setupMinutes','trialMinutes','cleaningMinutes','changeMoldMinutes','lineClearMinutes'))))
                standard_duration=process.get('duration_minutes')
                run_duration=duration_for_quantity(standard_duration, constraints, remaining, planned)
                resource_duration_minutes,resource_setup_minutes = device_times(
                    binding_by_process.get(str(process.get('c_process_code') or ''), []), remaining, constraints)
                if resource_duration_minutes and not run_duration:
                    constraints = {**constraints, 'taktResources': list(resource_duration_minutes)}
                    run_duration = min(resource_duration_minutes.values())
                if run_duration <= 0 and outside_allowed(constraints):
                    constraints = {**constraints, 'inhouseUnavailable': True}
                elif run_duration <= 0:
                    # The route gate above normally catches this. Keep the guard
                    # here as well because generated route structures can be
                    # malformed independently of the process-master row.
                    conflicts.append({'orderId': oid, 'reason': f"工序 {process.get('c_process_name') or process.get('c_process_code') or process['c_order_process_id']} 缺少有效标准工时", 'code': 'ROUTE_DURATION_MISSING', 'processIds': [process['c_order_process_id']]})
                    continue
                # Preparation is reserved once by the machine's actual adjacency
                # in the shared solver; processing duration must not include it.
                effective_duration=run_duration
                operations.append({'task_id':f'{oid}:{process["c_order_process_id"]}:{part_index}','order_id':oid,'product_id':order['c_product_id'],'specification':order.get('c_specification'),'order_due':order['d_customer_due_time'],'expected_arrival_time':release_at,'customer_grade':grade_cache[customer_id],'urgent':bool(order['b_urgent']),'process_id':process['c_order_process_id'],'process_code':process.get('c_process_code'),'process_name':process.get('c_process_name'),'sequence':process['n_sequence_no'],'duration':effective_duration,'run_duration':run_duration,'quantity':remaining,'setup_minutes':setup_minutes,'resource_candidates':constraints.get('resourceCandidates') or [],'resource_duration_minutes':resource_duration_minutes,'resource_setup_minutes':resource_setup_minutes,'constraints':constraints,
                                   'route_snapshot':route_snapshot(order_policies.get(oid), process['constraints'], standard_duration, path)})
            if conflicts and conflicts[-1].get('orderId') == oid and conflicts[-1].get('code') == 'ROUTE_DURATION_MISSING':
                del operations[order_operation_start:]
                break
            if fact and fact['status'] in RECEIVED and fact['returnedAt']:
                release_at = max(release_at, fact['returnedAt']) if release_at else fact['returnedAt']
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
        order_count=order_count, order_snapshot=order_snapshot,
        conflicts=conflicts,
    )
