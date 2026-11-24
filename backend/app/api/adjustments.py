from datetime import datetime
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission, require_any_permission
from app.services.ids import new_id
from app.services.adoption_baseline import current_adoption_baseline, save_adoption_baseline, lock_plan_writer, lock_adoption_state
from app.scheduling.version_validation import validate_version

router=APIRouter(prefix='/aps/tasks',tags=['manual-adjustment'])


@router.get('/adjustment-requests')
def list_adjustment_requests(status: str | None = None, db: Session = Depends(get_db),
                             user=Depends(require_any_permission('TASK_ADJUST_REQUEST', 'TASK_ADJUST_APPROVE', 'TASK_ADJUST', action='read'))):
    """Return the auditable adjustment queue used by production management."""
    clause = ' and c_request_status=:status' if status else ''
    rows = db.execute(text(f'''select * from t_aps_task_adjustment_request
        where (c_requested_by=:user or exists (
          select 1 from t_sys_acl_user_role ur join t_sys_acl_role_permission rp on rp.c_role_id=ur.c_role_id
          where ur.c_user_id=:user and rp.c_permission_code='TASK_ADJUST_APPROVE'
            and rp.c_permission_action='write')) {clause}
        order by d_requested_time desc'''), {'user': user['sub'], 'status': status}).mappings().all()
    return {'items': [dict(row) for row in rows]}


@router.post('/{task_id}/adjustment-requests')
def request_adjustment(task_id: str, payload: dict, db: Session = Depends(get_db),
                       user=Depends(require_permission('TASK_ADJUST_REQUEST'))):
    task = db.execute(text('''select t.*,v.c_schedule_status from t_aps_task_schedule_task t
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        where t.c_task_id=:id'''), {'id': task_id}).mappings().first()
    if not task:
        raise HTTPException(404, detail={'code': 'TASK_NOT_FOUND', 'message': '任务不存在'})
    if task['c_schedule_status'] != 'formal':
        raise HTTPException(409, detail={'code': 'SOURCE_VERSION_NOT_EDITABLE', 'message': '只能申请调整当前正式排产版本'})
    if task['b_frozen'] or task['c_task_status'] in ('running', 'completed', 'dispatched'):
        raise HTTPException(409, detail={'code': 'TASK_FROZEN', 'message': '任务已冻结，不能申请人工调整'})
    start = _adjustment_datetime(payload.get('planStartTime') or task['d_plan_start_time'], 'planStartTime')
    end = _adjustment_datetime(payload.get('planEndTime') or task['d_plan_end_time'], 'planEndTime')
    if end < start or (end == start and (task.get('j_schedule_details') or {}).get('processingMode') != 'outsource'):
        raise HTTPException(422, detail={'code': 'INVALID_TIME_RANGE', 'message': '结束时间必须晚于开始时间'})
    reason = str(payload.get('reason') or payload.get('remark') or '').strip()
    if not reason:
        raise HTTPException(422, detail={'code': 'ADJUSTMENT_REASON_REQUIRED', 'message': '申请人工调整必须填写原因'})
    if len(reason) > 1000:
        raise HTTPException(422, detail={'code': 'ADJUSTMENT_REASON_TOO_LONG', 'message': '调整原因不能超过1000个字符'})
    request_id = new_id('adjustreq')
    after = {'planStartTime': start.isoformat(), 'planEndTime': end.isoformat(), 'resourceId': payload.get('resourceId') or task['c_resource_id']}
    before = {'planStartTime': task['d_plan_start_time'].isoformat() if task['d_plan_start_time'] else None,
              'planEndTime': task['d_plan_end_time'].isoformat() if task['d_plan_end_time'] else None,
              'resourceId': task['c_resource_id']}
    db.execute(text('''insert into t_aps_task_adjustment_request
        (c_request_id,c_task_id,c_order_id,c_requested_by,d_old_start_time,d_old_end_time,
         d_requested_start_time,d_requested_end_time,c_reason,j_before_data,j_after_data)
        values (:id,:task,:order,:user,:old_start,:old_end,:start,:end,:reason,
                cast(:before as jsonb),cast(:after as jsonb))'''), {
        'id': request_id, 'task': task_id, 'order': task['c_order_id'], 'user': user['sub'],
        'old_start': task['d_plan_start_time'], 'old_end': task['d_plan_end_time'],
        'start': start, 'end': end, 'reason': reason,
        'before': json.dumps(before, ensure_ascii=False), 'after': json.dumps(after, ensure_ascii=False),
    })
    db.execute(text('''insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values (:log,:user,'TASK_ADJUST_REQUEST','task_adjustment',:id,cast(:after as jsonb),'success')'''), {
        'log': new_id('audit'), 'user': user['sub'], 'id': request_id,
        'after': json.dumps({'taskId': task_id, 'reason': reason, **after}, ensure_ascii=False),
    })
    db.commit()
    return {'requestId': request_id, 'taskId': task_id, 'status': 'pending', 'requested': after}


@router.post('/adjustment-requests/{request_id}/approve')
def approve_adjustment(request_id: str, payload: dict | None = None, db: Session = Depends(get_db),
                       user=Depends(require_permission('TASK_ADJUST_APPROVE'))):
    request = db.execute(text('select * from t_aps_task_adjustment_request where c_request_id=:id for update'), {'id': request_id}).mappings().first()
    if not request:
        raise HTTPException(404, detail={'code': 'ADJUSTMENT_REQUEST_NOT_FOUND', 'message': '调整申请不存在'})
    if request['c_request_status'] != 'pending':
        raise HTTPException(409, detail={'code': 'ADJUSTMENT_REQUEST_CLOSED', 'message': '调整申请已处理'})
    after = request['j_after_data'] if isinstance(request['j_after_data'], dict) else json.loads(request['j_after_data'] or '{}')
    current_version = db.execute(text('select n_expected_version from t_aps_task_schedule_task where c_task_id=:id'), {'id': request['c_task_id']}).scalar()
    result = adjust_task(request['c_task_id'], {
        'planStartTime': after.get('planStartTime'), 'planEndTime': after.get('planEndTime'),
        'resourceId': after.get('resourceId'), 'expectedVersion': (payload or {}).get('expectedVersion') or current_version or 1,
        'preview': False,
    }, db, user)
    # An approved request is an executable change: promote the validated
    # candidate immediately so the request cannot be marked applied while the
    # formal plan still points at the pre-approval snapshot.
    approved_version = result.get('scheduleVersionId')
    if approved_version:
        db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_status='formal'"))
        db.execute(text("update t_aps_version_schedule_version set c_schedule_status='formal',d_adopted_time=now(),d_update_time=now() where c_schedule_version_id=:id"), {'id': approved_version})
    remark = str((payload or {}).get('remark') or '').strip() or None
    db.execute(text('''update t_aps_task_adjustment_request set c_request_status='approved',
        c_approved_by=:user,d_decided_time=now(),d_applied_time=now(),c_decision_remark=:remark,
        d_update_time=now() where c_request_id=:id'''), {'id': request_id, 'user': user['sub'], 'remark': remark})
    db.execute(text('''insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values (:log,:user,'TASK_ADJUST_APPROVE','task_adjustment',:id,cast(:after as jsonb),'success')'''), {
        'log': new_id('audit'), 'user': user['sub'], 'id': request_id,
        'after': json.dumps({'status': 'approved', 'scheduleVersionId': result.get('scheduleVersionId'), 'remark': remark}, ensure_ascii=False),
    })
    db.commit()
    return {'requestId': request_id, 'taskId': request['c_task_id'], 'status': 'approved', **result}


@router.post('/adjustment-requests/{request_id}/reject')
def reject_adjustment(request_id: str, payload: dict | None = None, db: Session = Depends(get_db),
                      user=Depends(require_permission('TASK_ADJUST_APPROVE'))):
    request = db.execute(text('select * from t_aps_task_adjustment_request where c_request_id=:id for update'), {'id': request_id}).mappings().first()
    if not request:
        raise HTTPException(404, detail={'code': 'ADJUSTMENT_REQUEST_NOT_FOUND', 'message': '调整申请不存在'})
    if request['c_request_status'] != 'pending':
        raise HTTPException(409, detail={'code': 'ADJUSTMENT_REQUEST_CLOSED', 'message': '调整申请已处理'})
    remark = str((payload or {}).get('remark') or (payload or {}).get('reason') or '').strip()
    if not remark:
        raise HTTPException(422, detail={'code': 'DECISION_REMARK_REQUIRED', 'message': '驳回必须填写原因'})
    db.execute(text('''update t_aps_task_adjustment_request set c_request_status='rejected',
        c_approved_by=:user,d_decided_time=now(),c_decision_remark=:remark,d_update_time=now()
        where c_request_id=:id'''), {'id': request_id, 'user': user['sub'], 'remark': remark})
    db.execute(text('''insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values (:log,:user,'TASK_ADJUST_REJECT','task_adjustment',:id,cast(:after as jsonb),'success')'''), {
        'log': new_id('audit'), 'user': user['sub'], 'id': request_id,
        'after': json.dumps({'status': 'rejected', 'remark': remark}, ensure_ascii=False),
    })
    db.commit()
    return {'requestId': request_id, 'taskId': request['c_task_id'], 'status': 'rejected', 'remark': remark}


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
    validation=validate_version(db,task['c_schedule_version_id'],
        proposal={'task_id':task_id,'resource_id':resource_id,'start':start,'end':end},
        changed_ids={task_id},rebuild=True)
    return validation

def _status_candidate(task_id: str, new_status: str, db: Session, user_id: str, pause_remark: str = ''):
    lock_adoption_state(db)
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
    lock_plan_writer(db)
    adoption_baseline=current_adoption_baseline(db)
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
    if end < start or (end == start and (task.get('j_schedule_details') or {}).get('processingMode') != 'outsource'): raise HTTPException(422, detail={'code':'INVALID_TIME_RANGE','message':'结束时间必须晚于开始时间'})
    preview=bool(payload.get('preview',True))
    if not preview and payload.get('expectedVersion') is None:
        raise HTTPException(422, detail={'code':'EXPECTED_VERSION_REQUIRED','message':'保存人工调整必须提供 expectedVersion'})
    expected=int(payload.get('expectedVersion') or task.get('n_expected_version') or 1)
    if payload.get('expectedVersion') is not None and expected != int(task.get('n_expected_version') or 1): raise HTTPException(409,detail={'code':'TASK_VERSION_CONFLICT','message':'任务已被其他用户更新，请刷新后重试'})
    validation=_manual_adjustment_conflict(db,task,task_id,start,end,resource)
    conflict=validation['errors'][0] if validation['errors'] else None
    result={'taskId':task_id,'preview':preview,'before':{'start':task['d_plan_start_time'],'end':task['d_plan_end_time'],'resourceId':task['c_resource_id']},'after':{'start':start,'end':end,'resourceId':resource},'conflict':conflict,'valid':not bool(conflict)}
    if preview or conflict: return result
    # 保存调整时生成独立候选版本，原正式/历史版本保持只读。
    source=db.execute(text("select * from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='formal'"),{'id':task['c_schedule_version_id']}).mappings().first()
    if not source: raise HTTPException(409,detail={'code':'VERSION_NOT_FOUND','message':'任务所属排产版本不存在'})
    if source['c_schedule_status'] != 'formal': raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'只有当前正式排产版本允许人工调整'})
    new_version=new_id('adjver'); new_no='ADJ-'+new_version[-8:]
    db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values(:id,:no,'manual_adjust','candidate',:rule,:base,:user)"),{'id':new_version,'no':new_no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'user':user['sub']})
    save_adoption_baseline(db, new_version, adoption_baseline)
    all_tasks=db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:version order by d_plan_start_time'),{'version':task['c_schedule_version_id']}).mappings().all()
    for row in all_tasks:
        is_target=row['c_task_id']==task_id
        db.execute(text("insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details) values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"),{'task':new_id('task'),'version':new_version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':resource if is_target else row['c_resource_id'],'start':start if is_target else row['d_plan_start_time'],'end':end if is_target else row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'details':json.dumps(validation['details'].get(task_id,{}) if is_target else row.get('j_schedule_details') or {})})
    updated=1
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values (:log,:user,'TASK_ADJUST','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"),{'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps(result['before'],default=str),'after':json.dumps(result['after'],default=str)})
    db.commit(); result['saved']=True; result['scheduleVersionId']=new_version; result['scheduleVersionNo']=new_no; return result

@router.post('/{task_id}/rollback')
def rollback_task(task_id: str, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    lock_plan_writer(db)
    adoption_baseline=current_adoption_baseline(db)
    log=db.execute(text("select j_before_data,j_after_data from t_aud_log_operation_log where c_business_id=:id and c_action_code='TASK_ADJUST' order by d_create_time desc limit 1"),{'id':task_id}).mappings().first()
    if not log: raise HTTPException(404,detail={'code':'ADJUSTMENT_NOT_FOUND','message':'没有可撤销的人工调整'})
    before=log['j_before_data']; task=db.execute(text('select * from t_aps_task_schedule_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not task: raise HTTPException(404, detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    source=db.execute(text("select * from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='formal'"),{'id':task['c_schedule_version_id']}).mappings().first()
    if not source: raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'只有当前正式排产版本允许撤销调整'})
    restore_start=_adjustment_datetime(before.get('start'),'start')
    restore_end=_adjustment_datetime(before.get('end'),'end')
    validation=validate_version(db,task['c_schedule_version_id'],proposal={
        'task_id':task_id,'resource_id':before.get('resourceId'),'start':restore_start,'end':restore_end},
        changed_ids={task_id},rebuild=True)
    if not validation['valid']:
        raise HTTPException(409,detail={'code':'ROLLBACK_CONSTRAINT_VIOLATION','message':'原位置已不满足当前生产约束，不能撤销','conflicts':validation['errors']})
    new_version=new_id('rollback'); new_no='RBK-'+new_version[-8:]
    db.execute(text("insert into t_aps_version_schedule_version(c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by) values(:id,:no,'rollback','candidate',:rule,:base,:user)"),{'id':new_version,'no':new_no,'rule':source['c_rule_version_id'],'base':source['c_data_baseline_id'],'user':user['sub']})
    save_adoption_baseline(db, new_version, adoption_baseline)
    rows=db.execute(text('select * from t_aps_task_schedule_task where c_schedule_version_id=:version'),{'version':task['c_schedule_version_id']}).mappings().all()
    for row in rows:
        target=row['c_task_id']==task_id
        db.execute(text("""insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"""), {'task':new_id('task'),'version':new_version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':before.get('resourceId') if target else row['c_resource_id'],'start':restore_start if target else row['d_plan_start_time'],'end':restore_end if target else row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'details':json.dumps(validation['details'].get(task_id,{}) if target else row.get('j_schedule_details') or {})})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'TASK_ROLLBACK','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps(before,default=str),'after':json.dumps({'scheduleVersionId':new_version,'restored':before},default=str)})
    db.commit(); return {'taskId':task_id,'status':'rolled_back','scheduleVersionId':new_version,'scheduleVersionNo':new_no}

@router.post('/{task_id}/pause')
def pause_task(task_id: str, payload: dict | None = None, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    lock_adoption_state(db)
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
    lock_adoption_state(db)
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
