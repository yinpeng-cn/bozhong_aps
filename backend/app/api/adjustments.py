from datetime import datetime, timedelta
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.scheduling.constraint_model import ConstraintService

router=APIRouter(prefix='/aps/tasks',tags=['manual-adjustment'])


def _adjustment_datetime(value, field_name):
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, detail={'code': 'INVALID_TIME', 'message': f'{field_name} 必须是带时区的 ISO-8601 时间'}) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise HTTPException(422, detail={'code': 'INVALID_TIME', 'message': f'{field_name} 必须是带时区的 ISO-8601 时间'})
    return parsed


def _manual_adjustment_conflict(db, task, task_id, start, end, resource_id):
    """Validate a manual move against the same hard capacity boundaries as CP-SAT."""
    overlap = db.execute(text("""select c_task_id from t_aps_task_schedule_task
        where c_schedule_version_id=:version and c_task_id<>:task
          and c_resource_id=:resource and d_plan_start_time < :end and d_plan_end_time > :start
        limit 1"""), {
        'version': task['c_schedule_version_id'], 'task': task_id, 'resource': resource_id,
        'start': start, 'end': end,
    }).scalar()
    if overlap:
        return {'code': 'RESOURCE_OVERLAP', 'taskId': str(overlap), 'message': '人工调整后与同一设备任务时间重叠'}
    resource = db.execute(text("""select c_resource_id,c_resource_code,c_workshop_code,c_timezone,j_capability_data
        from t_res_base_resource where c_resource_id=:id and b_enabled=true
          and c_resource_status='available' and c_workshop_code is not null"""), {'id': resource_id}).mappings().first()
    if not resource:
        return {'code': 'RESOURCE_UNAVAILABLE', 'message': '指定设备不存在、无车间或当前不可用'}
    horizon=max(1, int((end-start).total_seconds()/60))
    service=ConstraintService(db, start, horizon)
    blocked=[]
    blocked.extend(service.calendar_blocks(dict(resource)))
    blocked.extend(service.unavailable_blocks(resource_id))
    if any(start_min < horizon and end_min > 0 for start_min, end_min in blocked):
        return {'code': 'RESOURCE_UNAVAILABLE_WINDOW', 'message': '人工调整时段落在班次外、停机或 MES 故障区间'}
    operation_row=db.execute(text("""select o.c_product_id,p.c_process_code,p.j_process_constraints
        from t_aps_task_schedule_task t
        join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        where t.c_task_id=:task"""), {'task': task_id}).mappings().first()
    if operation_row:
        constraints=operation_row['j_process_constraints'] or {}
        if isinstance(constraints, str):
            try: constraints=json.loads(constraints)
            except (TypeError, ValueError): constraints={}
        operation={'product_id': operation_row['c_product_id'], 'process_code': operation_row['c_process_code'], 'constraints': constraints}
        if not service.candidate_resources(operation, operation_row['c_product_id'], [dict(resource)]):
            return {'code': 'RESOURCE_CAPABILITY_MISMATCH', 'message': '指定设备不具备该产品或工序能力'}
        # 调试时间是目标产品在目标设备上的设备占用，人工移动也必须给
        # 前后任务留出这段时间，不能只校验任务本体是否重叠。
        target_operation = operation
        neighbours = db.execute(text('''select t.c_task_id,t.d_plan_start_time,t.d_plan_end_time,
                o.c_product_id,p.c_process_code,p.c_process_name,p.j_process_constraints
            from t_aps_task_schedule_task t
            join t_ord_base_production_order o on o.c_order_id=t.c_order_id
            left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
            left join t_mst_route_process p on p.c_process_id=op.c_process_id
            where t.c_schedule_version_id=:version and t.c_task_id<>:task and t.c_resource_id=:resource
            order by t.d_plan_start_time'''), {'version': task['c_schedule_version_id'], 'task': task_id, 'resource': resource_id}).mappings().all()
        before = [row for row in neighbours if row['d_plan_end_time'] <= start]
        after = [row for row in neighbours if row['d_plan_start_time'] >= end]
        previous = max(before, key=lambda row: row['d_plan_end_time']) if before else None
        following = min(after, key=lambda row: row['d_plan_start_time']) if after else None
        def operation_for(row):
            if not row or not row.get('c_process_code'):
                return None
            constraints = row.get('j_process_constraints') or {}
            if isinstance(constraints, str):
                try: constraints = json.loads(constraints)
                except (TypeError, ValueError): constraints = {}
            return {'product_id': row.get('c_product_id'), 'process_code': row.get('c_process_code'), 'process_name': row.get('c_process_name'), 'constraints': constraints}
        if previous and operation_for(previous):
            gap, _ = service.transition(operation_for(previous), target_operation, resource.get('c_resource_code'))
            if start < previous['d_plan_end_time'] + timedelta(minutes=gap):
                return {'code': 'DEBUG_TIME_REQUIRED', 'message': f'目标任务前需要预留 {gap} 分钟设备调试时间'}
        if following and operation_for(following):
            gap, _ = service.transition(target_operation, operation_for(following), resource.get('c_resource_code'))
            if following['d_plan_start_time'] < end + timedelta(minutes=gap):
                return {'code': 'DEBUG_TIME_REQUIRED', 'message': f'目标任务后续任务需要预留 {gap} 分钟设备调试时间'}
    return None

def _status_candidate(task_id: str, new_status: str, db: Session, user_id: str, pause_remark: str = ''):
    task=db.execute(text('select * from t_aps_task_schedule_task where c_task_id=:id'), {'id':task_id}).mappings().first()
    if not task: raise HTTPException(404, detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    source=db.execute(text("select * from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='formal' for update"), {'id':task['c_schedule_version_id']}).mappings().first()
    if not source: raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'只有当前正式排产版本允许变更状态'})
    version=new_id('statusver'); no=('PAUSE-' if new_status=='paused' else 'RESUME-')+version[-8:]
    db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values(:id,:no,'manual_status','candidate',:rule,:base,:user)"), {'id':version,'no':no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'user':user_id})
    rows=db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:version'), {'version':task['c_schedule_version_id']}).mappings().all()
    target_task_id = None
    for row in rows:
        copied_task_id = new_id('task')
        if row['c_task_id'] == task_id:
            target_task_id = copied_task_id
        is_target = row['c_task_id'] == task_id
        reason = (pause_remark or '暂停') if is_target and new_status == 'paused' else (None if is_target and new_status == 'planned' else row['c_freeze_reason'])
        db.execute(text("""insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"""), {'task':copied_task_id,'version':version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':row['c_resource_id'],'start':row['d_plan_start_time'],'end':row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':new_status if is_target else row['c_task_status'],'reason':reason,'frozen':row['b_frozen'],'details':json.dumps(row.get('j_schedule_details') or {})})
    # Pause/resume is an operational status change initiated from the current
    # plan page.  Promote the immutable snapshot immediately so a refresh sees
    # the same state; a separate adopt click is not exposed by that workflow.
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='formal',d_adopted_time=now(),d_update_time=now() where c_schedule_version_id=:id"), {'id': version})
    return version, no, target_task_id

@router.post('/{task_id}/adjust')
def adjust_task(task_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    task=db.execute(text('select * from t_aps_task_schedule_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not task: raise HTTPException(404,detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    current_formal=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if current_formal != task['c_schedule_version_id']:
        raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'人工调整只允许当前正式排产版本'})
    if task['b_frozen'] or task['c_task_status'] in ('running','completed','dispatched'):
        raise HTTPException(409,detail={'code':'TASK_FROZEN','message':'任务已冻结，不能人工调整'})
    start=_adjustment_datetime(payload.get('planStartTime') or task['d_plan_start_time'], 'planStartTime')
    end=_adjustment_datetime(payload.get('planEndTime') or task['d_plan_end_time'], 'planEndTime')
    resource=payload.get('resourceId') or task['c_resource_id']
    if end <= start: raise HTTPException(422, detail={'code':'INVALID_TIME_RANGE','message':'结束时间必须晚于开始时间'})
    preview=bool(payload.get('preview',True))
    if not preview and payload.get('expectedVersion') is None:
        raise HTTPException(422, detail={'code':'EXPECTED_VERSION_REQUIRED','message':'保存人工调整必须提供 expectedVersion'})
    expected=int(payload.get('expectedVersion') or task.get('n_expected_version') or 1)
    if payload.get('expectedVersion') is not None and expected != int(task.get('n_expected_version') or 1): raise HTTPException(409,detail={'code':'TASK_VERSION_CONFLICT','message':'任务已被其他用户更新，请刷新后重试'})
    conflict=_manual_adjustment_conflict(db, task, task_id, start, end, resource)
    result={'taskId':task_id,'preview':preview,'before':{'start':task['d_plan_start_time'],'end':task['d_plan_end_time'],'resourceId':task['c_resource_id']},'after':{'start':start,'end':end,'resourceId':resource},'conflict':conflict,'valid':not bool(conflict)}
    if preview or conflict: return result
    # 保存调整时生成独立候选版本，原正式/历史版本保持只读。
    source=db.execute(text("select * from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='formal'"),{'id':task['c_schedule_version_id']}).mappings().first()
    if not source: raise HTTPException(409,detail={'code':'VERSION_NOT_FOUND','message':'任务所属排产版本不存在'})
    if source['c_schedule_status'] != 'formal': raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'只有当前正式排产版本允许人工调整'})
    new_version=new_id('adjver'); new_no='ADJ-'+new_version[-8:]
    db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values(:id,:no,'manual_adjust','candidate',:rule,:base,:user)"),{'id':new_version,'no':new_no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'user':user['sub']})
    all_tasks=db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:version order by d_plan_start_time'),{'version':task['c_schedule_version_id']}).mappings().all()
    for row in all_tasks:
        is_target=row['c_task_id']==task_id
        db.execute(text("insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details) values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"),{'task':new_id('task'),'version':new_version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':resource if is_target else row['c_resource_id'],'start':start if is_target else row['d_plan_start_time'],'end':end if is_target else row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'details':json.dumps(row.get('j_schedule_details') or {})})
    updated=1
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values (:log,:user,'TASK_ADJUST','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"),{'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps(result['before'],default=str),'after':json.dumps(result['after'],default=str)})
    db.commit(); result['saved']=True; result['scheduleVersionId']=new_version; result['scheduleVersionNo']=new_no; return result

@router.post('/{task_id}/rollback')
def rollback_task(task_id: str, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    log=db.execute(text("select j_before_data,j_after_data from t_aud_log_operation_log where c_business_id=:id and c_action_code='TASK_ADJUST' order by d_create_time desc limit 1"),{'id':task_id}).mappings().first()
    if not log: raise HTTPException(404,detail={'code':'ADJUSTMENT_NOT_FOUND','message':'没有可撤销的人工调整'})
    before=log['j_before_data']; task=db.execute(text('select * from t_aps_task_schedule_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not task: raise HTTPException(404, detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    source=db.execute(text("select * from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='formal'"),{'id':task['c_schedule_version_id']}).mappings().first()
    if not source: raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'只有当前正式排产版本允许撤销调整'})
    new_version=new_id('rollback'); new_no='RBK-'+new_version[-8:]
    db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values(:id,:no,'rollback','candidate',:rule,:base,:user)"),{'id':new_version,'no':new_no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'user':user['sub']})
    rows=db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:version'),{'version':task['c_schedule_version_id']}).mappings().all()
    for row in rows:
        target=row['c_task_id']==task_id
        db.execute(text("""insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"""), {'task':new_id('task'),'version':new_version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':before.get('resourceId') if target else row['c_resource_id'],'start':before.get('start') if target else row['d_plan_start_time'],'end':before.get('end') if target else row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'details':json.dumps(row.get('j_schedule_details') or {})})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'TASK_ROLLBACK','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps(before,default=str),'after':json.dumps({'scheduleVersionId':new_version,'restored':before},default=str)})
    db.commit(); return {'taskId':task_id,'status':'rolled_back','scheduleVersionId':new_version,'scheduleVersionNo':new_no}

@router.post('/{task_id}/pause')
def pause_task(task_id: str, payload: dict | None = None, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    before=db.execute(text('select c_task_status from t_aps_task_schedule_task where c_task_id=:id'),{'id':task_id}).scalar()
    if before in (None,'completed','running','dispatched'): raise HTTPException(409,detail={'code':'TASK_CANNOT_PAUSE','message':'任务当前状态不允许暂停'})
    remark=str((payload or {}).get('remark') or '').strip()
    if len(remark) > 64:
        raise HTTPException(422, detail={'code':'PAUSE_REMARK_TOO_LONG','message':'暂停备注不能超过64个字符'})
    version,no,new_task_id=_status_candidate(task_id,'paused',db,user['sub'],remark)
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'TASK_PAUSE','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps({'status':before},default=str),'after':json.dumps({'status':'paused'},default=str)})
    db.commit(); return {'taskId':new_task_id or task_id,'previousTaskId':task_id,'status':'paused','remark':remark,'scheduleVersionId':version,'scheduleVersionNo':no}

@router.post('/{task_id}/resume')
def resume_task(task_id: str, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    task=db.execute(text('select * from t_aps_task_schedule_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not task:
        raise HTTPException(404,detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    if task['c_task_status'] != 'paused':
        # A caller may still hold the pre-pause ID. Resolve it to the matching
        # paused task in the current formal snapshot for backward compatibility.
        current=db.execute(text("""select t.* from t_aps_task_schedule_task t
            join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
            where v.c_schedule_status='formal' and t.c_order_id=:order and t.c_order_process_id=:process and t.c_task_status='paused'
            order by t.d_create_time desc limit 1"""), {'order':task['c_order_id'],'process':task['c_order_process_id']}).mappings().first()
        if not current:
            raise HTTPException(409, detail={'code':'TASK_NOT_PAUSED','message':'任务当前不是暂停状态'})
        task_id=str(current['c_task_id'])
    version,no,new_task_id=_status_candidate(task_id,'planned',db,user['sub'])
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'TASK_RESUME','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps({'status':'paused'}),'after':json.dumps({'status':'planned'})})
    db.commit(); return {'taskId':new_task_id or task_id,'previousTaskId':task_id,'status':'planned','scheduleVersionId':version,'scheduleVersionNo':no}
