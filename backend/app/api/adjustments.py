from datetime import datetime
import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission, require_any_permission
from app.scheduling.rolling_progress import inherited_details
from app.scheduling.work_details import valid_schedule_details
from app.services.dispatch_boundary import DISPATCH_FACT, PENDING_SCHEDULE, can_change_plan_status, require_unreserved
from app.services.schedule_visibility import visible_tasks
from app.services.sync_transaction import DeferredCommitSession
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
    task = db.execute(text('''select t.*,v.c_schedule_status from v_aps_effective_schedule_task t
        join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        where t.c_task_id=:id'''), {'id': task_id}).mappings().first()
    if not task:
        raise HTTPException(404, detail={'code': 'TASK_NOT_FOUND', 'message': '任务不存在'})
    if task['c_schedule_status'] != 'formal':
        raise HTTPException(409, detail={'code': 'SOURCE_VERSION_NOT_EDITABLE', 'message': '只能申请调整当前正式排产版本'})
    require_unreserved(db, task_id)
    if task['b_frozen'] or task['c_task_status'] in ('running', 'in_progress', 'completed', 'dispatched'):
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
    lock_adoption_state(db)
    after = request['j_after_data'] if isinstance(request['j_after_data'], dict) else json.loads(request['j_after_data'] or '{}')
    current_version = db.execute(text('select n_expected_version from t_aps_task_schedule_task where c_task_id=:id'), {'id': request['c_task_id']}).scalar()
    result = adjust_task(request['c_task_id'], {
        'planStartTime': after.get('planStartTime'), 'planEndTime': after.get('planEndTime'),
        'resourceId': after.get('resourceId'), 'expectedVersion': (payload or {}).get('expectedVersion') or current_version or 1,
        'preview': False,
    }, DeferredCommitSession(db), user)
    if not result.get('saved'):
        raise HTTPException(409, detail=result.get('conflict') or {'message':'任务调整未保存'})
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

def _change_plan_status(db, user_id, task_ids, action, *, source_id=None, remark=''):
    lock_adoption_state(db)
    source = db.execute(text("""select c_schedule_version_id,c_rule_version_id,c_data_baseline_id
        from t_aps_version_schedule_version where c_schedule_status='formal'
        order by d_adopted_time desc nulls last limit 1 for update""")).mappings().first()
    if not source or (source_id and source['c_schedule_version_id'] != source_id):
        raise HTTPException(409, detail={'code': 'SOURCE_VERSION_NOT_EDITABLE', 'message': '正式排产版本已变更，请刷新后重试'})
    current = source['c_schedule_version_id']
    cte, params, _ = visible_tasks(db, user_id, effective_only=True, permission_code='TASK_ADJUST', action='write')
    targets = db.execute(text(cte + f""" select t.*,o.c_order_status,
        dispatch.c_status as dispatch_status,dispatch.c_first_batch_id as dispatch_batch
        from visible_tasks t join t_ord_base_production_order o using(c_order_id)
        left join lateral ({DISPATCH_FACT}) dispatch on true
        where t.c_schedule_version_id=:version and t.c_task_id=any(:ids)"""),
        {**params, 'version': current, 'ids': task_ids}).mappings().all()
    if len(targets) != len(task_ids):
        raise HTTPException(409, detail={'code': 'TASK_SELECTION_CHANGED', 'message': '有任务已变更或超出操作范围，请刷新后重试'})
    pause = action == 'pause'
    for task in targets:
        if task['dispatch_batch'] or task['dispatch_status']:
            raise HTTPException(409, detail={'code': 'TASK_DISPATCH_PROTECTED', 'taskId': task['c_task_id'],
                'message': '所选任务中有任务已进入 MES 派工，请在原批次核对。'})
        if not can_change_plan_status(task) or (task['c_task_status'] == 'paused') == pause:
            raise HTTPException(409, detail={'code': 'TASK_STATE_CHANGED', 'taskId': task['c_task_id'],
                'message': '所选任务中有任务状态已变更、已冻结或已结案，请刷新后重试'})
    if pause and len(remark) > 64:
        raise HTTPException(422, detail={'code': 'PAUSE_REMARK_TOO_LONG', 'message': '暂停备注不能超过64个字符'})

    new_status = 'paused' if pause else PENDING_SCHEDULE
    version = new_id('statusver')
    number = ('PAUSE-' if pause else 'RESUME-') + version[-8:]
    db.execute(text("""insert into t_aps_version_schedule_version
        (c_schedule_version_id,c_schedule_version_no,c_schedule_version_type,c_schedule_status,c_rule_version_id,c_data_baseline_id,c_created_by)
        values(:id,:number,'manual_status','candidate',:rule,:base,:user)"""),
        {'id': version, 'number': number, 'rule': source['c_rule_version_id'], 'base': source['c_data_baseline_id'], 'user': user_id})
    rows = db.execute(text('''select t.*, r.c_workshop_code as resource_workshop
        from v_aps_effective_schedule_task t left join t_res_base_resource r using(c_resource_id)
        where t.c_schedule_version_id=:version'''), {'version': current}).mappings().all()
    target_ids, copied, changed = set(task_ids), [], {}
    for row in rows:
        old_id = row['c_task_id']
        copy_id = new_id('task')
        is_target = old_id in target_ids
        cleared_slot = is_target and not pause
        details = inherited_details(row)
        if is_target:
            changed[old_id] = copy_id
        if cleared_slot:
            if row['d_plan_start_time'] and not valid_schedule_details(row):
                details.pop('processingMinutes', None)
            for field in ('resourceId', 'start', 'end', 'setupStart', 'setupMinutes', 'toolInstanceIds', 'workSegments'):
                details.pop(field, None)
            if not details.get('workshopCode') and row['resource_workshop']:
                details['workshopCode'] = row['resource_workshop']
        reason = ((remark or '暂停') if pause else None) if is_target else row['c_freeze_reason']
        copied.append({'task': copy_id, 'version': version, 'order': row['c_order_id'],
            'process': row['c_order_process_id'], 'resource': None if cleared_slot else row['c_resource_id'],
            'start': None if cleared_slot else row['d_plan_start_time'], 'end': None if cleared_slot else row['d_plan_end_time'],
            'qty': row['n_plan_quantity'], 'status': new_status if is_target else row['c_task_status'],
            'reason': reason, 'frozen': row['b_frozen'], 'details': json.dumps(details)})
    db.execute(text("""insert into t_aps_task_schedule_task
        (c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,
         n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
        values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"""), copied)
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values(:log,:user,:action,'schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""),
        [{'log': new_id('audit'), 'user': user_id, 'action': 'TASK_PAUSE' if pause else 'TASK_RESUME',
          'id': task['c_task_id'], 'before': json.dumps({'status': task['c_task_status']}),
          'after': json.dumps({'status': new_status, 'scheduleVersionId': version, 'remark': remark if pause else ''})}
         for task in targets])
    db.execute(text("update t_aps_version_schedule_version set c_schedule_status='archived' where c_schedule_version_id=:id"),
               {'id': current})
    db.execute(text("""update t_aps_version_schedule_version set c_schedule_status='formal',d_adopted_time=now(),d_update_time=now()
        where c_schedule_version_id=:id"""), {'id': version})
    db.commit()
    return {'scheduleVersionId': version, 'scheduleVersionNo': number, 'status': new_status,
            'items': [{'previousTaskId': task_id, 'taskId': changed[task_id]} for task_id in task_ids]}


@router.post('/status/batch')
def batch_task_status(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    action, source_id, task_ids = payload.get('action'), payload.get('scheduleVersionId'), payload.get('taskIds')
    if action not in ('pause', 'resume') or not isinstance(source_id, str) or not source_id.strip():
        raise HTTPException(422, detail={'code': 'TASK_STATUS_INPUT_INVALID', 'message': '请选择有效的暂停或恢复操作及正式排产版本'})
    if not isinstance(task_ids, list) or not task_ids or any(not isinstance(i, str) or not i.strip() for i in task_ids):
        raise HTTPException(422, detail={'code': 'TASK_IDS_REQUIRED', 'message': '请选择任务'})
    ids = list(dict.fromkeys(i.strip() for i in task_ids))
    return _change_plan_status(db, user['sub'], ids, action, source_id=source_id.strip(),
                               remark=str(payload.get('remark') or '').strip())


@router.post('/{task_id}/adjust')
def adjust_task(task_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    lock_adoption_state(db)
    adoption_baseline=current_adoption_baseline(db)
    task=db.execute(text('select * from v_aps_effective_schedule_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not task: raise HTTPException(404,detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    current_formal=db.execute(text("select c_schedule_version_id from t_aps_version_schedule_version where c_schedule_status='formal' order by d_adopted_time desc nulls last limit 1")).scalar()
    if current_formal != task['c_schedule_version_id']:
        raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'人工调整只允许当前正式排产版本'})
    require_unreserved(db, task_id)
    if task['b_frozen'] or task['c_task_status'] in ('running','in_progress','completed','dispatched'):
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
    all_tasks=db.execute(text('select * from v_aps_effective_schedule_task where c_schedule_version_id=:version order by d_plan_start_time'),{'version':task['c_schedule_version_id']}).mappings().all()
    for row in all_tasks:
        is_target=row['c_task_id']==task_id
        db.execute(text("insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details) values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"),{'task':new_id('task'),'version':new_version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':resource if is_target else row['c_resource_id'],'start':start if is_target else row['d_plan_start_time'],'end':end if is_target else row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'details':json.dumps(validation['details'].get(task_id,{}) if is_target else inherited_details(row))})
    updated=1
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values (:log,:user,'TASK_ADJUST','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"),{'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps(result['before'],default=str),'after':json.dumps(result['after'],default=str)})
    db.commit(); result['saved']=True; result['scheduleVersionId']=new_version; result['scheduleVersionNo']=new_no; return result

@router.post('/{task_id}/rollback')
def rollback_task(task_id: str, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    lock_adoption_state(db)
    adoption_baseline=current_adoption_baseline(db)
    log=db.execute(text("select j_before_data,j_after_data from t_aud_log_operation_log where c_business_id=:id and c_action_code='TASK_ADJUST' order by d_create_time desc limit 1"),{'id':task_id}).mappings().first()
    if not log: raise HTTPException(404,detail={'code':'ADJUSTMENT_NOT_FOUND','message':'没有可撤销的人工调整'})
    before=log['j_before_data']; task=db.execute(text('select * from v_aps_effective_schedule_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not task: raise HTTPException(404, detail={'code':'TASK_NOT_FOUND','message':'任务不存在'})
    source=db.execute(text("select * from t_aps_version_schedule_version where c_schedule_version_id=:id and c_schedule_status='formal'"),{'id':task['c_schedule_version_id']}).mappings().first()
    if not source: raise HTTPException(409, detail={'code':'SOURCE_VERSION_NOT_EDITABLE','message':'只有当前正式排产版本允许撤销调整'})
    require_unreserved(db, task_id)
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
    rows=db.execute(text('select * from v_aps_effective_schedule_task where c_schedule_version_id=:version'),{'version':task['c_schedule_version_id']}).mappings().all()
    for row in rows:
        target=row['c_task_id']==task_id
        db.execute(text("""insert into t_aps_task_schedule_task(c_task_id,c_schedule_version_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity,c_task_status,c_freeze_reason,b_frozen,n_expected_version,j_schedule_details)
            values(:task,:version,:order,:process,:resource,:start,:end,:qty,:status,:reason,:frozen,1,cast(:details as jsonb))"""), {'task':new_id('task'),'version':new_version,'order':row['c_order_id'],'process':row['c_order_process_id'],'resource':before.get('resourceId') if target else row['c_resource_id'],'start':restore_start if target else row['d_plan_start_time'],'end':restore_end if target else row['d_plan_end_time'],'qty':row['n_plan_quantity'],'status':row['c_task_status'],'reason':row['c_freeze_reason'],'frozen':row['b_frozen'],'details':json.dumps(validation['details'].get(task_id,{}) if target else inherited_details(row))})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'TASK_ROLLBACK','schedule_task',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':task_id,'before':json.dumps(before,default=str),'after':json.dumps({'scheduleVersionId':new_version,'restored':before},default=str)})
    db.commit(); return {'taskId':task_id,'status':'rolled_back','scheduleVersionId':new_version,'scheduleVersionNo':new_no}

@router.post('/{task_id}/pause')
def pause_task(task_id: str, payload: dict | None = None, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    remark = str((payload or {}).get('remark') or '').strip()
    result = _change_plan_status(db, user['sub'], [task_id], 'pause', remark=remark)
    return {**result['items'][0], 'status': result['status'], 'remark': remark,
            'scheduleVersionId': result['scheduleVersionId'], 'scheduleVersionNo': result['scheduleVersionNo']}


@router.post('/{task_id}/resume')
def resume_task(task_id: str, db: Session=Depends(get_db), user=Depends(require_permission('TASK_ADJUST'))):
    lock_adoption_state(db)
    # Old callers can hold the original task ID from before the snapshot changed.
    current = db.execute(text("""select t.c_task_id from v_aps_effective_schedule_task t
        join t_aps_version_schedule_version v using(c_schedule_version_id)
        where v.c_schedule_status='formal' and t.c_task_status='paused'
          and (t.c_task_id=:id or t.j_schedule_details->'executionSourceTaskIds' ? :id)
        order by (t.c_task_id=:id) desc,t.d_create_time desc limit 1"""), {'id': task_id}).scalar()
    result = _change_plan_status(db, user['sub'], [current or task_id], 'resume')
    return {**result['items'][0], 'status': result['status'],
            'scheduleVersionId': result['scheduleVersionId'], 'scheduleVersionNo': result['scheduleVersionNo']}
