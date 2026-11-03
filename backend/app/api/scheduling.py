from app.services.order_quantity import below_minimum_order_quantity
from app.services.execution_completion import (
    COMPLETION_TOLERANCE, TOLERANCE_COMPLETION_REASON,
    reported_task_is_complete, remaining_to_schedule,
)
from app.services.workshop_binding import process_workshops
from datetime import datetime, timezone, timedelta
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.schemas.api import ScheduleRunRequest, AdoptRequest, RollingRequest
from app.security import get_current_user, require_permission
from app.scheduling.engine import run_schedule
from app.services.ids import new_id
from app.services.customer_grade import current_customer_grade
from app.scheduling.work_details import save_schedule_details, valid_schedule_details
from app.scheduling.constraint_model import ConstraintService
from app.scheduling.snapshot_builder import build_planning_snapshot
from app.scheduling.planning_models import scenario_policy
from app.scheduling.unified_model import UnifiedCPSATSolver
import json

ROLLING_PROTECTED_STATUSES = frozenset({'completed', 'cancelled', 'in_progress', 'running', 'dispatched'})


def rolling_task_selection(all_rows, requested_task_ids=None, allow_dispatched_ids=None):
    """Return movable rolling tasks while keeping protected work inherited."""
    rows = [dict(row) for row in all_rows]
    by_id = {str(row['c_task_id']): row for row in rows}
    requested = None if requested_task_ids is None else {str(task_id) for task_id in requested_task_ids}
    eligible_order = lambda row: not below_minimum_order_quantity(row.get('n_order_quantity')) and row.get('_order_status') != 'source_excluded'
    allowed_dispatched = {str(task_id) for task_id in (allow_dispatched_ids or ())}
    missing = sorted(requested - set(by_id)) if requested is not None else []
    requested_rows = [by_id[task_id] for task_id in sorted(requested)] if requested is not None and not missing else []
    blocked = sorted(
        str(row['c_task_id']) for row in requested_rows
        if (row.get('c_task_status') in ROLLING_PROTECTED_STATUSES and str(row['c_task_id']) not in allowed_dispatched)
        or row.get('b_frozen') or not eligible_order(row)
    )
    if requested is not None:
        selected_orders = {row['c_order_id'] for row in requested_rows}
    else:
        selected_orders = {
            row['c_order_id'] for row in rows
            if (row.get('c_task_status') not in ROLLING_PROTECTED_STATUSES or str(row['c_task_id']) in allowed_dispatched)
            and not row.get('b_frozen') and eligible_order(row)
        }
    selected_ids = {
        str(row['c_task_id']) for row in rows
        if row['c_order_id'] in selected_orders
        and (row.get('c_task_status') not in ROLLING_PROTECTED_STATUSES or str(row['c_task_id']) in allowed_dispatched)
        and not row.get('b_frozen') and eligible_order(row)
    }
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
        duration=max(1, int(row['_duration'].total_seconds()/60))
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
                'customer_grade': grade_cache[customer_id],
                'urgent': bool(row.get('b_urgent')),
                'process_code': row.get('c_process_code'),
                'sequence': row.get('n_sequence_no') or 0,
            },
        })
    snapshot=build_planning_snapshot(
        process_workshops=process_workshops(db),
        data_baseline_id='rolling-runtime', rule_version_id='rolling-runtime',
        tasks=tasks, resources=resources,
        formal_occupancy=[dict(row) for row in inherited_rows], allow_empty=True,
    )
    release_minutes=max([0]+[max(0,(task['earliest_start']-started).total_seconds()/60) for task in tasks if task.get('earliest_start')])
    horizon=max(1440, sum(task['duration_minutes'] for task in tasks)*2)+int(release_minutes)+1
    result=UnifiedCPSATSolver(db, started, horizon, max_time_seconds=30, workers=8).solve(snapshot, scenario_policy('rolling'))
    if result.status not in ('optimal', 'feasible', 'timeout_with_solution'):
        raise HTTPException(409, detail={
            'code':'ROLLING_INFEASIBLE',
            'message':'滚动排程在班次、停机、资源约束下无可行解',
            'solverStatus':result.status,
            'conflicts':result.conflicts,
        })
    by_id={item['task_id']: item for item in result.tasks}
    for row in rows:
        row['_solved'] = by_id[row['c_task_id']]
    return [(row, by_id[row['c_task_id']]['resource_id'], by_id[row['c_task_id']]['start'], by_id[row['c_task_id']]['end']) for row in rows]

def _solve_rolling_cp_sat(db, rows, inherited_rows, started):
    """Compatibility name for the single shared rolling solver entry point."""
    return _solve_rolling_unified(db, rows, inherited_rows, started)


router=APIRouter(prefix='/aps',tags=['scheduling'])

@router.post('/schedule-runs')
def schedule(body: ScheduleRunRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    return run_schedule(db,body.order_ids,body.rule_version_id,body.algorithm_mode,user['sub'])

@router.get('/schedule-versions')
def versions(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('select c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_algorithm_run_id,c_created_by,n_expected_version,d_adopted_time,d_create_time from t_aps_version_schedule_version order by d_create_time desc')).mappings().all()
    return {'items':[dict(x) for x in rows]}

@router.get('/schedule-versions/{version_id}/tasks')
def tasks(version_id: str, db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select t.*,o.c_order_no,o.c_product_id,o.c_route_id,o.c_route_code,p.c_process_name,p.c_process_code,
        p.j_process_constraints,resource.c_resource_code,
        route_path.c_route_process_path
        from t_aps_task_schedule_task t
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join t_res_base_resource resource on resource.c_resource_id=t.c_resource_id
        left join lateral (select string_agg(coalesce(p2.c_process_name,p2.c_process_code), ' → ' order by op2.n_sequence_no) as c_route_process_path
            from t_ord_route_order_process op2 join t_mst_route_process p2 on p2.c_process_id=op2.c_process_id
            where op2.c_order_id=o.c_order_id) route_path on true
        where t.c_schedule_version_id=:id order by t.c_resource_id,t.d_plan_start_time'''),{'id':version_id}).mappings().all()
    items=[dict(row) for row in rows]
    previous={}
    service=ConstraintService(db,datetime.now(timezone.utc),1)
    for item in items:
        predecessor=previous.get(item['c_resource_id'])
        details=valid_schedule_details(item)
        item['n_setup_minutes']=details.get('setupMinutes',0)
        item['n_processing_minutes']=details.get('processingMinutes')
        item['d_setup_start_time']=details.get('setupStart')
        item['j_work_segments']=details.get('workSegments',[])
        if predecessor:
            def operation(row):
                return {'product_id':row['c_product_id'],'process_code':row['c_process_code'],
                        'process_name':row['c_process_name'],'constraints':row['j_process_constraints'] or {},
                        'selectedToolInstances':valid_schedule_details(row).get('toolInstanceIds',[])}
            minutes,_=service.transition(operation(predecessor),operation(item),item['c_resource_code'])
            if not details:
                item['n_setup_minutes']=minutes
            item['c_setup_predecessor_task_id']=predecessor['c_task_id']
        if item['n_setup_minutes']:
            if not predecessor:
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
    # 锁定候选和当前正式版本，避免两个计划员同时切换正式版本。
    row=db.execute(text("select c_schedule_status,n_expected_version from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='candidate' for update"),{'id':version_id}).mappings().first()
    if not row: raise HTTPException(409,detail={'code':'VERSION_NOT_CANDIDATE','message':'候选版本不存在或已处理'})
    if int(body.expected_version) != int(row['n_expected_version']): raise HTTPException(409,detail={'code':'VERSION_CONFLICT','message':'排产版本已被其他用户更新，请刷新后重试'})
    task_count=db.execute(text('select count(*) from t_aps_task_schedule_task where c_schedule_version_id=:id'),{'id':version_id}).scalar_one()
    if int(task_count or 0) <= 0:
        raise HTTPException(409,detail={'code':'VERSION_EMPTY','message':'候选版本没有可执行任务，不能采纳为空的正式排产版本'})
    db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' for update")).all()
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    updated=db.execute(text("update t_aps_version_schedule_version set c_schedule_status='formal',d_adopted_time=now(),d_update_time=now(),n_expected_version=n_expected_version+1 where c_schedule_version_id=:id and c_schedule_status='candidate' and n_expected_version=:expected"),{'id':version_id,'expected':body.expected_version})
    if updated.rowcount != 1: raise HTTPException(409,detail={'code':'VERSION_CONFLICT','message':'排产版本已被其他用户更新，请刷新后重试'})
    db.execute(text("update t_ord_base_production_order set c_order_status='scheduled',d_update_time=now() where c_order_id in (select distinct c_order_id from t_aps_task_schedule_task where c_schedule_version_id=:id)"),{'id':version_id})
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'SCHEDULE_ADOPT','schedule_version',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':version_id,'after':json.dumps({'status':'formal'})})
    db.commit(); return {'scheduleVersionId':version_id,'status':'formal'}

@router.post('/rolling-versions')
def rolling(body: RollingRequest, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_RUN'))):
    source=db.execute(text("select c_rule_version_id,c_data_baseline_id,c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id"),{'id':body.schedule_version_id}).mappings().first()
    if not source: raise HTTPException(404,detail={'code':'VERSION_NOT_FOUND','message':'排产版本不存在'})
    current_formal=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if source['c_schedule_status'] != 'formal' or current_formal != body.schedule_version_id: raise HTTPException(409,detail={'code':'ROLLING_SOURCE_NOT_FORMAL','message':'滚动计划只能基于当前正式排产版本生成'})
    vid=new_id('roll'); no='ROLL-'+vid[-8:]
    db.execute(text("insert into t_aps_version_schedule_version (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values (:id,:no,'rolling','candidate',:rule,:base,:by)"),{'id':vid,'no':no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'by':user['sub']})
    all_rows=db.execute(text('''select t.*,o.n_order_quantity,o.c_order_status as _order_status,o.c_customer_id,o.c_customer_grade_snapshot,o.b_urgent,o.c_product_id,o.d_customer_due_time,o.d_expected_arrival_time,p.c_process_code,p.j_process_constraints as _constraints,op.n_sequence_no,
        progress.actual_quantity,progress.report_event_count
        from t_aps_task_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral (select coalesce(sum(e.n_report_quantity),0) as actual_quantity,
            count(*) as report_event_count from t_mes_actual_execution e
            where e.c_task_id=t.c_task_id and e.c_event_type in ('report','completed')) progress on true
        where t.c_schedule_version_id=:version order by t.d_plan_start_time'''),{'version':body.schedule_version_id}).mappings().all()
    all_rows=[dict(row) for row in all_rows]
    for row in all_rows:
        if row['c_task_status'] != 'cancelled' and reported_task_is_complete(
            row['n_plan_quantity'],row['actual_quantity'],row['report_event_count']
        ):
            row.update(c_task_status='completed',b_frozen=True,c_freeze_reason=TOLERANCE_COMPLETION_REASON)
    excluded_requested = [row['c_task_id'] for row in all_rows if row['c_task_id'] in (body.task_ids or []) and below_minimum_order_quantity(row['n_order_quantity'])]
    if excluded_requested:
        raise HTTPException(422, detail={'code':'ORDER_QUANTITY_BELOW_MINIMUM','message':'订单数量小于500，不参与滚动重排','taskIds':excluded_requested})
    # 显式选择任务时自动纳入同订单的未执行工艺链；保护任务永远只进入继承占用。
    # 已下发 MES 的任务本身属于执行保护边界；只有 MES 已回传部分完成量时，
    # 才允许把剩余量作为新的滚动任务重排，原任务仍保留在正式版本占用中。
    allow_dispatched = set()
    if body.task_ids:
        requested_ids = {str(task_id) for task_id in body.task_ids}
        for row in all_rows:
            if str(row['c_task_id']) not in requested_ids or row['c_task_status'] != 'dispatched' or row['b_frozen']:
                continue
            actual = row['actual_quantity']
            if 0 < float(actual) < float(row['n_plan_quantity'] or 0):
                allow_dispatched.add(str(row['c_task_id']))
    selected_ids, selected_orders, missing, blocked = rolling_task_selection(
        all_rows, body.task_ids if body.task_ids else None, allow_dispatched
    )
    if missing:
        raise HTTPException(404, detail={'code':'ROLLING_TASK_NOT_FOUND','message':'滚动任务不存在','taskIds':missing})
    if blocked:
        raise HTTPException(409, detail={'code':'ROLLING_TASK_FROZEN','message':'已执行、已下发或冻结任务不能作为滚动重排对象','taskIds':blocked})
    rows=[dict(row) for row in all_rows if row['c_task_id'] in selected_ids]
    inherited_rows=[row for row in all_rows if row['c_task_id'] not in selected_ids or (row['c_task_status'] in ('completed','in_progress','running','dispatched') and row['c_task_id'] not in allow_dispatched) or row['b_frozen']]
    rolling_rows=[]; inserted_count=0; inherited_count=0
    for row in rows:
        remaining=remaining_to_schedule(row['n_plan_quantity'],row['actual_quantity'],row['report_event_count'],row['c_task_status']=='completed')
        if remaining <= 0:
            row['_remaining']=0; row['_duration']=timedelta(minutes=1)
        else:
            full_qty=max(1.0,float(row['n_plan_quantity'] or 0)); row['_remaining']=remaining
            details=valid_schedule_details(row)
            if details.get('processingMinutes'):
                processing=timedelta(minutes=details['processingMinutes'])
            else:
                # Legacy versions lack solver facts. Count working minutes,
                # never the overnight closure, before applying remaining qty.
                from app.scheduling.unified_model import working_windows, working_minute
                span=max(1,int((row['d_plan_end_time']-row['d_plan_start_time']).total_seconds()/60))
                resource=db.execute(text('select * from t_res_base_resource where c_resource_id=:id'),{'id':row['c_resource_id']}).mappings().one()
                calendar=ConstraintService(db,row['d_plan_start_time'],span)
                processing=timedelta(minutes=working_minute(working_windows(calendar.calendar_blocks(resource),span),span))
            row['_duration']=max(timedelta(minutes=1),processing*(remaining/full_qty))
        rolling_rows.append(row)
    solved=_solve_rolling_cp_sat(db,[r for r in rolling_rows if r['_remaining']>0],inherited_rows,datetime.now(timezone.utc))
    solved_by_id={row['c_task_id']:(resource,start,end) for row,resource,start,end in solved}
    for row in all_rows:
        if row['c_task_id'] not in selected_ids or (row['c_task_status'] in ('completed','in_progress','running','dispatched') and row['c_task_id'] not in allow_dispatched) or row['b_frozen']:
            # 未受影响、已执行和冻结任务完整继承到候选版本。
            db.execute(text("insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details) values (:task,:ver,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,:expected,cast(:details as jsonb))"), {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':row['c_resource_id'],'start':row['d_plan_start_time'],'end':row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'expected':row.get('n_expected_version') or 1,'details':json.dumps(row.get('j_schedule_details') or {})})
            inherited_count+=1
            continue
        remaining=next(x['_remaining'] for x in rolling_rows if x['c_task_id']==row['c_task_id'])
        if remaining <= 0:
            db.execute(text("insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version) values (:task,:ver,:order,:process,:resource,:start,:end,:qty,'completed',:reason,true,:expected)"), {'task':new_id('task'),'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':row['c_resource_id'],'start':row['d_plan_start_time'],'end':row['d_plan_end_time'],'qty':row['n_plan_quantity'],'reason':TOLERANCE_COMPLETION_REASON,'expected':row.get('n_expected_version') or 1})
            inserted_count+=1; continue
        resource,start,end=solved_by_id[row['c_task_id']]
        persisted_task_id=new_id('task')
        db.execute(text("insert into t_aps_task_schedule_task (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen) values (:task,:ver,:order,:process,:resource,:start,:end,:qty,'planned',:reason,:frozen)"),{'task':persisted_task_id,'ver':vid,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':resource,'start':start,'end':end,'qty':remaining,'reason':row['c_freeze_reason'],'frozen':row['b_frozen']})
        save_schedule_details(db,persisted_task_id,next(r['_solved'] for r in rolling_rows if r['c_task_id']==row['c_task_id']))
        inserted_count+=1
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'ROLLING_CREATE','schedule_version',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':vid,'after':json.dumps({'sourceVersionId':body.schedule_version_id,'taskCount':inserted_count,'inheritedTaskCount':inherited_count})})
    db.commit(); return {'scheduleVersionId':vid,'scheduleVersionNo':no,'status':'candidate','taskCount':inserted_count,'inheritedTaskCount':inherited_count}

@router.post('/schedule-versions/compare')
def compare_versions(payload: dict, db: Session=Depends(get_db), user=Depends(get_current_user)):
    ids=payload.get('versionIds') or payload.get('version_ids') or []
    if len(ids)<2: raise HTTPException(422,detail={'code':'COMPARE_REQUIRES_TWO','message':'至少选择两个排产版本'})
    rows=db.execute(text("select c_schedule_version_id,c_schedule_version_no,c_schedule_status,c_schedule_version_type,c_rule_version_id,c_data_baseline_id,d_create_time from t_aps_version_schedule_version where c_schedule_version_id = any(:ids)"),{'ids':ids}).mappings().all()
    summaries=[]
    for row in rows:
        metrics=db.execute(text("select count(*) as task_count,count(*) filter (where d_plan_end_time>o.d_customer_due_time) as late_count,max(d_plan_end_time) as latest_end from t_aps_task_schedule_task t left join t_ord_base_production_order o on o.c_order_id=t.c_order_id where t.c_schedule_version_id=:id"),{'id':row['c_schedule_version_id']}).mappings().one()
        summaries.append({**dict(row),**dict(metrics)})
    return {'items':summaries,'differences':{'versions':len(rows)}}

@router.get('/rolling-comparison')
def rolling_comparison(version_id: str | None = None, db: Session=Depends(get_db), user=Depends(get_current_user)):
    current=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if version_id and version_id != current: raise HTTPException(409, detail={'code':'VERSION_NOT_CURRENT_FORMAL','message':'只能查询当前正式版本的滚动对比'})
    version=version_id or current
    if not version: return {'versionId':None,'items':[]}
    rows=db.execute(text('''select t.c_task_id,t.c_order_id,t.c_order_process_id,t.c_resource_id,t.n_plan_quantity,t.d_plan_start_time,t.d_plan_end_time,t.c_task_status,
        o.c_order_no,o.c_product_id,o.c_route_id,o.c_route_code,p.c_process_name,p.c_process_code,o.d_customer_due_time,
        route_path.c_route_process_path,
        coalesce(sum(case when e.c_event_type in ('report','completed') then e.n_report_quantity else 0 end),0) as actual_quantity,
        count(*) filter (where e.c_event_type in ('report','completed')) as report_event_count
        from t_aps_task_schedule_task t
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join lateral (select string_agg(coalesce(p2.c_process_name,p2.c_process_code), ' → ' order by op2.n_sequence_no) as c_route_process_path
            from t_ord_route_order_process op2 join t_mst_route_process p2 on p2.c_process_id=op2.c_process_id
            where op2.c_order_id=o.c_order_id) route_path on true
        left join t_mes_actual_execution e on e.c_task_id=t.c_task_id
        where t.c_schedule_version_id=:version
        group by t.c_task_id,t.c_order_id,t.c_order_process_id,t.c_resource_id,t.n_plan_quantity,t.d_plan_start_time,t.d_plan_end_time,t.c_task_status,
                 o.c_order_no,o.c_product_id,o.c_route_id,o.c_route_code,p.c_process_name,p.c_process_code,o.d_customer_due_time,route_path.c_route_process_path
        order by t.d_plan_start_time'''),{'version':version}).mappings().all()
    items=[]
    for row in rows:
        item=dict(row)
        item['has_report']=bool(item['report_event_count'])
        item['completed_by_tolerance']=item['c_task_status']!='cancelled' and reported_task_is_complete(item['n_plan_quantity'],item['actual_quantity'],item['has_report'])
        if item['completed_by_tolerance']:
            item['c_task_status']='completed'
        item['rolling_quantity']=remaining_to_schedule(item['n_plan_quantity'],item['actual_quantity'],item['has_report'],item['c_task_status']=='completed')
        items.append(item)
    return {'versionId':version,'completionTolerance':float(COMPLETION_TOLERANCE),'items':items,'totalPlanQuantity':sum((x['n_plan_quantity'] or 0) for x in items),'totalActualQuantity':sum((x['actual_quantity'] or 0) for x in items),'totalRollingQuantity':sum(x['rolling_quantity'] for x in items)}
