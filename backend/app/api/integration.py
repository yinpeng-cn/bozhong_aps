from fastapi import APIRouter, Depends, HTTPException
from datetime import datetime, timezone
import json
import hashlib
import math
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.customer_grade import current_customer_grade
from app.config.settings import get_settings
import httpx
from app.services.error_codes import ERP_ORDER_IDEMPOTENCY_PAYLOAD_CONFLICT
from app.api.integration_sync import _order_sync_gate
from app.services.execution_completion import apply_report_completion

router=APIRouter(prefix='/integration',tags=['integration'])

def _source_time(value, *, error_code='INVALID_SOURCE_UPDATE_TIME', message='sourceUpdateTime 必须是 ISO-8601 时间'):
    if value is None: return None
    if isinstance(value, datetime): return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(422, detail={'code':error_code,'message':message})

def _validate_mes_execution(payload: dict, db: Session, parsed_time: datetime, event_type: str) -> float:
    """Validate an execution fact against the APS task before it is persisted."""
    task_id = payload.get('taskId')
    if not task_id:
        raise HTTPException(422, detail={'code':'TASK_ID_REQUIRED','message':'执行事实必须提供 taskId'})
    task = db.execute(text("""select c_task_id,c_order_id,c_order_process_id,c_resource_id,n_plan_quantity,
        d_plan_start_time,c_task_status from t_aps_task_schedule_task where c_task_id=:task for update"""), {'task': task_id}).mappings().first()
    if not task:
        raise HTTPException(422, detail={'code':'MES_TASK_NOT_FOUND','message':'taskId 不存在于 APS 正式任务事实'})
    if payload.get('orderId') and str(payload['orderId']) != str(task['c_order_id']):
        raise HTTPException(422, detail={'code':'MES_ORDER_MISMATCH','message':'orderId 与 APS 任务不一致'})
    if payload.get('orderProcessId') and str(payload['orderProcessId']) != str(task['c_order_process_id']):
        raise HTTPException(422, detail={'code':'MES_PROCESS_MISMATCH','message':'orderProcessId 与 APS 任务不一致'})
    if payload.get('resourceId') and str(payload['resourceId']) != str(task['c_resource_id']):
        raise HTTPException(422, detail={'code':'MES_RESOURCE_MISMATCH','message':'resourceId 与 APS 任务不一致'})
    if task['d_plan_start_time'] and parsed_time < task['d_plan_start_time']:
        raise HTTPException(422, detail={'code':'MES_EVENT_BEFORE_TASK_START','message':'eventTime 不能早于任务计划开始时间'})
    raw_report = payload.get('reportQuantity')
    raw_good = payload.get('goodQuantity')
    raw_scrap = payload.get('scrapQuantity')
    try:
        report = float(raw_report if raw_report is not None else (float(raw_good or 0) + float(raw_scrap or 0)))
        good = float(raw_good or 0); scrap = float(raw_scrap or 0)
    except (TypeError, ValueError):
        raise HTTPException(422, detail={'code':'MES_QUANTITY_INVALID','message':'报工数量必须是非负数字'})
    if report < 0 or good < 0 or scrap < 0 or good + scrap > report + 1e-9:
        raise HTTPException(422, detail={'code':'MES_QUANTITY_INVALID','message':'报工、良品和废品数量关系无效'})
    if task['n_plan_quantity'] is not None and event_type in {'report','completed','scrap'}:
        current = float(db.execute(text("""select coalesce(sum(n_report_quantity),0) from t_mes_actual_execution
            where c_task_id=:task and c_event_type in ('report','completed','scrap')"""), {'task': task_id}).scalar() or 0)
        if current + report > float(task['n_plan_quantity']) + 1e-9:
            raise HTTPException(422, detail={'code':'MES_QUANTITY_EXCEEDS_PLAN','message':'累计报工数量超过计划数量'})
    if event_type in {'report','scrap'} and task['c_task_status'] == 'completed':
        raise HTTPException(409, detail={'code':'MES_TASK_ALREADY_COMPLETED','message':'已完成任务禁止继续普通报工'})
    if event_type == 'completed':
        duplicate = db.execute(text("select 1 from t_mes_actual_execution where c_task_id=:task and c_event_type='completed' limit 1"), {'task': task_id}).scalar()
        if duplicate:
            raise HTTPException(409, detail={'code':'MES_COMPLETION_DUPLICATE','message':'同一任务不允许重复完成事件'})
    return report

@router.post('/mes/events')
def mes_event(payload: dict, db: Session=Depends(get_db), user=Depends(get_current_user)):
    event_type=str(payload.get('eventType') or '')
    allowed={'started','report','completed','paused','device_fault','device_recovered','scrap'}
    if event_type not in allowed:
        raise HTTPException(422, detail={'code':'EVENT_TYPE_INVALID','message':'eventType 必须属于协议定义枚举'})
    event_time=payload.get('eventTime')
    if not event_time:
        raise HTTPException(422, detail={'code':'EVENT_TIME_REQUIRED','message':'eventTime 不能为空'})
    try:
        parsed_time=datetime.fromisoformat(str(event_time).replace('Z','+00:00'))
        if parsed_time.tzinfo is None: raise ValueError
    except ValueError as exc:
        raise HTTPException(422, detail={'code':'EVENT_TIME_INVALID','message':'eventTime 必须是带时区的 ISO-8601 时间'}) from exc
    key=str(payload.get('idempotencyKey') or payload.get('eventId') or new_id('event'))
    existing=db.execute(text('select c_event_id,j_event_data from t_mes_actual_execution where c_idempotency_key=:key'),{'key':key}).mappings().first()
    if existing:
        old = existing['j_event_data'] if isinstance(existing['j_event_data'], dict) else json.loads(existing['j_event_data'] or '{}')
        if old != payload:
            raise HTTPException(409, detail={'code':'MES_IDEMPOTENCY_PAYLOAD_CONFLICT','message':'同一幂等键对应的事件内容发生变化'})
        return {'eventId':existing['c_event_id'],'duplicate':True}
    eid=str(payload.get('eventId') or new_id('mes'))
    if db.execute(text('select 1 from t_mes_actual_execution where c_event_id=:event'), {'event': eid}).scalar():
        raise HTTPException(409, detail={'code':'MES_EVENT_ID_CONFLICT','message':'eventId 已存在但幂等键不同'})
    report = _validate_mes_execution(payload, db, parsed_time, event_type) if event_type in {'started','report','completed','paused','scrap'} else 0
    db.execute(text("insert into t_mes_actual_execution (c_event_id,c_task_id,c_order_id,c_order_process_id,c_event_type,n_report_quantity,d_event_time,c_equipment_status,j_event_data,c_idempotency_key) values (:eid,:task,:order,:process,:type,:qty,:time,:status,cast(:data as jsonb),:key)"),{'eid':eid,'task':payload.get('taskId'),'order':payload.get('orderId'),'process':payload.get('orderProcessId'),'type':event_type,'qty':report,'time':parsed_time,'status':payload.get('equipmentStatus'),'data':json.dumps(payload, ensure_ascii=False, default=str),'key':key})
    completion=apply_report_completion(db,payload['taskId'],eid,event_type,user['sub']) if event_type in {'report','completed'} else {}
    db.commit(); return {'eventId':eid,'duplicate':False,'status':'accepted',**completion}
@router.get('/logs')
def logs(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('select * from t_int_log_interface_log order by d_request_time desc limit 100')).mappings().all()
    return {'items':[dict(x) for x in rows]}

@router.post('/mes/push')
def push_mes(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from fastapi import HTTPException
    version_id=payload.get('scheduleVersionId')
    if not version_id:
        raise HTTPException(422,detail={'code':'VERSION_REQUIRED','message':'必须指定排产版本'})
    version=db.execute(text("select c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id"),{'id':version_id}).scalar()
    if version != 'formal':
        raise HTTPException(409,detail={'code':'VERSION_NOT_FORMAL','message':'只有当前正式版本允许推送 MES'})
    batch_id=str(payload.get('batchId') or new_id('mesbatch'))
    # 网络重试/重复点击必须返回原批次结果，不能再次创建任务或写入重复日志。
    prior=db.execute(text("select j_response_summary from t_int_log_interface_log where c_interface_no='IF-MES-003' and c_idempotency_key=:key limit 1"), {'key':f'{version_id}:{batch_id}'}).scalar()
    if prior:
        return {**(prior if isinstance(prior, dict) else json.loads(prior)), 'batchId':batch_id, 'duplicate':True}
    requested=payload.get('taskIds') or []
    task_rows=db.execute(text("""select t.c_task_id,t.c_order_id,t.c_order_process_id,t.c_resource_id,t.d_plan_start_time,t.d_plan_end_time,t.n_plan_quantity,
        o.c_order_no,o.c_product_id,op.c_process_id,op.n_sequence_no,p.c_process_code
        from t_aps_task_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        where t.c_schedule_version_id=:id and t.c_task_status in ('planned','ready')"""),{'id':version_id}).mappings().all()
    if requested: task_rows=[row for row in task_rows if row['c_task_id'] in requested]
    requested_set=set(requested); available_set={row['c_task_id'] for row in task_rows}
    # 未知任务属于接口协议错误，不能混入本批次任务结果，否则会造成
    # total/success/failed 与实际下发任务数量不一致。
    protocol_errors=[{'taskId':tid,'reason':'任务不存在、版本不匹配或任务状态不可下发'} for tid in sorted(requested_set-available_set)]
    if not task_rows:
        unknown_items=[{'taskId':tid,'status':'failed','reason':'任务不存在、版本不匹配或任务状态不可下发'} for tid in sorted(requested_set)]
        empty_status='failed' if unknown_items else 'empty'
        empty={'batchId':batch_id,'status':empty_status,'total':len(unknown_items),'success':0,'failed':len(unknown_items),'items':unknown_items,'protocolErrors':protocol_errors}
        db.execute(text("insert into t_int_log_interface_log (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary) values (:log,'IF-MES-003','OUT',:key,:batch,:status,:http_status,0,cast(:req as jsonb),cast(:resp as jsonb))"), {'log':new_id('ilog'),'key':f'{version_id}:{batch_id}','batch':batch_id,'status':empty_status,'http_status':422 if unknown_items else 200,'req':json.dumps(payload,ensure_ascii=False),'resp':json.dumps(empty,ensure_ascii=False)})
        db.commit(); return empty
    ids=[x['c_task_id'] for x in task_rows]
    # 任务级幂等：同一正式版本任务只能被一个首批次创建。
    existing_dispatch=db.execute(text("select c_task_id,c_status,c_first_batch_id from t_int_mes_dispatch_task where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'version':version_id,'ids':ids}).mappings().all()
    blocked_dispatch=[dict(x) for x in existing_dispatch if x['c_status'] in ('reserved','sent','success','partial')]
    if blocked_dispatch:
        if all(x['c_status']=='success' for x in blocked_dispatch):
            replay={'batchId':batch_id,'status':'success','total':len(ids),'success':len(ids),'failed':0,'items':[{'taskId':tid,'status':'success','replayed':True} for tid in ids],'protocolErrors':[],'compensationRequired':False,'duplicate':True}
            return replay
        raise HTTPException(409,detail={'code':'MES_TASK_ALREADY_DISPATCHED','message':'批次中包含已下发或已预留的任务','tasks':blocked_dispatch})
    for task_id in ids:
        # 任务级幂等：同一正式版本任务即使换批次重试，也只能保留一条事实记录，
        # 后续由状态机更新批次和重试信息，不能因主键冲突返回 500。
        db.execute(text("insert into t_int_mes_dispatch_task(c_schedule_version_id,c_task_id,c_first_batch_id,c_status) values(:version,:task,:batch,'reserved') on conflict (c_schedule_version_id,c_task_id) do nothing"), {'version':version_id,'task':task_id,'batch':batch_id})
    db.flush()
    settings=get_settings()
    external_items=[]
    external_error_reason=None
    retry_count=0
    status_query_attempted=False; status_query_failed=False; status_query_unconfirmed=False
    if settings.mes_base_url:
        dispatch_tasks=[{'taskId':row['c_task_id'],'scheduleVersionId':version_id,'orderNo':row['c_order_no'],'orderId':row['c_order_id'],'productId':row['c_product_id'],'processId':row['c_order_process_id'],'processCode':row['c_process_code'],'sequence':row['n_sequence_no'],'resourceId':row['c_resource_id'],'quantity':float(row['n_plan_quantity'] or 0),'startTime':row['d_plan_start_time'].isoformat() if row['d_plan_start_time'] else None,'endTime':row['d_plan_end_time'].isoformat() if row['d_plan_end_time'] else None,'operation':'dispatch','idempotencyKey':f'{batch_id}:{row["c_task_id"]}'} for row in task_rows]
        headers={'Authorization':f'Bearer {settings.mes_api_token}'} if settings.mes_api_token else {}
        for attempt in range(3):
            try:
                with httpx.Client(timeout=settings.integration_timeout_seconds) as client:
                    response=client.post(settings.mes_base_url.rstrip('/')+'/api/v1/dispatch',json={'batchId':batch_id,'scheduleVersionId':version_id,'tasks':dispatch_tasks},headers=headers)
                    response.raise_for_status(); external_items=(response.json() or {}).get('items') or []
                retry_count=attempt
                break
            except httpx.TimeoutException as exc:
                # 超时不能立即重复 POST，先查询 MES 是否已接收本批次。
                retry_count=attempt+1; external_error_reason=f'MES调用超时：{exc.__class__.__name__}'
                status_url=settings.mes_status_url or settings.mes_base_url.rstrip('/')+'/api/v1/dispatch/status'
                status_query_attempted=True
                try:
                    with httpx.Client(timeout=settings.integration_timeout_seconds) as client:
                        status_response=client.get(status_url,params={'batchId':batch_id},headers=headers)
                        status_response.raise_for_status(); status_items=(status_response.json() or {}).get('items') or []
                    # A successful empty status response is still unconfirmed.
                    # Stop retrying POST and route the batch to compensation.
                    external_items=status_items
                    status_query_unconfirmed=not bool(status_items)
                    break
                except Exception:
                    status_query_failed=True
                    # 无法确认 MES 是否已接收时，必须进入补偿队列，禁止再次 POST。
                    break
            except Exception as exc:
                retry_count=attempt+1; external_error_reason=f'MES调用失败：{exc.__class__.__name__}'
                external_items=[]
    else:
        external_error_reason='MES_BASE_URL 未配置，未执行本地伪下发'
    if settings.mes_base_url and not external_items and status_query_attempted and (status_query_failed or status_query_unconfirmed):
        external_error_reason='MES 推送超时且接收状态未确认，已进入补偿队列，禁止继续重复下发'
    valid_task_ids=list(ids)
    # total 必须覆盖原始请求集合，未知任务也作为失败项返回，不能在过滤
    # 数据库任务时被悄悄丢弃。
    requested_ids=list(requested_set if requested else valid_task_ids)
    requested_id_set=set(requested_ids)
    # 每个请求任务只保留一个最终结果。先建立失败默认值，只有第一个
    # 合法的 MES 结果可以覆盖它；重复结果只记录协议错误，不追加结果。
    result_by_task_id={tid:{'taskId':tid,'status':'failed','reason':next((x['reason'] for x in protocol_errors if x['taskId']==tid), external_error_reason or 'MES未返回该任务接收结果')} for tid in requested_ids}
    seen_ids=set(); successful_ids=[]; validated_items=[]
    for item in external_items:
        tid=item.get('taskId'); status=item.get('status')
        if tid not in requested_id_set or tid not in set(valid_task_ids):
            protocol_errors.append({'taskId':tid,'reason':'MES返回未知任务，未纳入本批次'})
            continue
        if tid in seen_ids:
            protocol_errors.append({'taskId':tid,'reason':'MES重复返回任务结果'})
            continue
        seen_ids.add(tid); validated_items.append(item)
        if status in ('success','accepted'):
            result_by_task_id[tid]={'taskId':tid,'status':'success'}
            successful_ids.append(tid)
        else:
            result_by_task_id[tid]={'taskId':tid,'status':'failed','reason':item.get('reason') or 'MES拒绝下发'}
    if not settings.mes_base_url:
        # 未配置外部 MES 时所有任务都保持失败默认值。
        successful_ids=[]
    success_count=len(successful_ids)
    failed_count=len(requested_ids)-success_count
    final_items=[result_by_task_id[tid] for tid in requested_ids]
    final_status='success' if failed_count == 0 else ('partial' if success_count else 'failed')
    if status_query_failed or status_query_unconfirmed:
        final_status='COMPENSATION_REQUIRED'
    if not settings.mes_base_url or not external_items:
        http_status=503
    else:
        http_status=200
    ids=successful_ids
    compensation_required=bool(status_query_failed or status_query_unconfirmed)
    if compensation_required:
        db.execute(text("""insert into t_int_mes_compensation_task
            (c_compensation_id,c_batch_id,c_schedule_version_id,c_status,c_reason,n_retry_count,c_owner_id,d_last_attempt_time,j_payload,j_requested_task_ids)
            values(:id,:batch,:version,'pending',:reason,:retry,:owner,now(),cast(:payload as jsonb),cast(:task_ids as jsonb))
            on conflict(c_schedule_version_id,c_batch_id) do update set c_status='pending',c_reason=excluded.c_reason,n_retry_count=excluded.n_retry_count,d_last_attempt_time=now(),j_payload=excluded.j_payload,j_requested_task_ids=excluded.j_requested_task_ids,d_update_time=now()"""), {'id':new_id('mescomp'),'batch':batch_id,'version':version_id,'reason':external_error_reason or 'MES 接收状态未知','retry':retry_count,'owner':user['sub'],'payload':json.dumps(payload,ensure_ascii=False,default=str),'task_ids':json.dumps(requested_ids)})
        db.execute(text("update t_int_mes_dispatch_task set c_status='pending',d_update_time=now() where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'version':version_id,'ids':requested_ids})
    else:
        dispatch_status_by_id={item['taskId']: ('success' if item.get('status')=='success' else 'failed') for item in final_items}
        for task_id, task_status in dispatch_status_by_id.items():
            if task_id in set(valid_task_ids):
                db.execute(text("update t_int_mes_dispatch_task set c_status=:status,c_last_batch_id=:batch,n_retry_count=n_retry_count+1,c_last_error=:error,d_confirmed_time=case when :confirmed then now() else d_confirmed_time end,d_update_time=now() where c_schedule_version_id=:version and c_task_id=:task"), {'status':task_status,'confirmed':task_status=='success','batch':batch_id,'error':None if task_status=='success' else (external_error_reason or 'MES未确认接收'),'version':version_id,'task':task_id})
    db.execute(text("update t_aps_task_schedule_task set c_task_status='dispatched',d_update_time=now() where c_schedule_version_id=:version and c_task_id = any(:ids)"),{'version':version_id,'ids':ids})
    if ids:
        db.execute(text("update t_int_mes_dispatch_task set c_status='success',d_update_time=now() where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'version':version_id,'ids':ids})
    successful_order_ids={row['c_order_id'] for row in task_rows if row['c_task_id'] in set(ids)}
    for order_id in {x['c_order_id'] for x in task_rows}:
        order_task_ids={x['c_task_id'] for x in task_rows if x['c_order_id']==order_id}
        order_success=order_task_ids.intersection(set(ids))
        status='dispatched' if order_success and order_success==order_task_ids else ('partially_dispatched' if order_success else 'dispatch_failed')
        db.execute(text("update t_ord_base_production_order set c_order_status=:status,d_update_time=now() where c_order_id=:order"),{'status':status,'order':order_id})
    db.execute(text("insert into t_int_log_interface_log (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary) values (:log,'IF-MES-003','OUT',:key,:batch, :status,:http_status,:retry_count,cast(:req as jsonb),cast(:resp as jsonb))"),{'log':new_id('ilog'),'key':f'{version_id}:{batch_id}','batch':batch_id,'status':final_status,'http_status':http_status,'retry_count':retry_count,'req':json.dumps(payload,ensure_ascii=False),'resp':json.dumps({'success':success_count,'failed':failed_count,'protocolErrors':protocol_errors,'statusQueryAttempted':status_query_attempted,'statusQueryFailed':status_query_failed,'statusQueryUnconfirmed':status_query_unconfirmed,'compensationRequired':compensation_required},ensure_ascii=False)})
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values (:log,:user,'MES_PUSH','schedule_version',:version,cast(:after as jsonb),:audit_status)"), {'log':new_id('audit'),'user':user['sub'],'version':version_id,'audit_status':final_status,'after':json.dumps({'batchId':batch_id,'total':len(requested_ids),'success':success_count,'failed':failed_count,'protocolErrors':protocol_errors,'compensationRequired':compensation_required},ensure_ascii=False)})
    db.commit()
    return {'batchId':batch_id,'status':final_status,'total':len(requested_ids),'success':success_count,'failed':failed_count,'items':final_items,'protocolErrors':protocol_errors,'compensationRequired':compensation_required,'statusQueryAttempted':status_query_attempted,'statusQueryFailed':status_query_failed,'statusQueryUnconfirmed':status_query_unconfirmed}

@router.get('/mes/compensations')
def list_mes_compensations(status: str|None=None, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    where=' where c_status=:status' if status else ''; rows=db.execute(text(f'select * from t_int_mes_compensation_task{where} order by d_create_time desc'), {'status':status} if status else {}).mappings().all(); return {'items':[dict(row) for row in rows]}

@router.post('/mes/compensations/{compensation_id}/close')
def close_mes_compensation(compensation_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    current=db.execute(text("select c_status from t_int_mes_compensation_task where c_compensation_id=:id for update"), {'id':compensation_id}).scalar()
    if current is None: raise HTTPException(404,detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在'})
    if current != 'success': raise HTTPException(409,detail={'code':'COMPENSATION_NOT_CONFIRMED','message':'只有 MES 已确认接收的补偿任务才能关闭'})
    result=db.execute(text("update t_int_mes_compensation_task set c_status='closed',c_owner_id=:owner,d_completed_time=now(),d_update_time=now() where c_compensation_id=:id and c_status='success'"), {'id':compensation_id,'owner':user['sub']})
    if result.rowcount != 1: raise HTTPException(404,detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在或已关闭'})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'MES_COMPENSATION_CLOSE','mes_compensation',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':compensation_id,'after':json.dumps({'status':'closed'})}); db.commit(); return {'compensationId':compensation_id,'status':'closed'}

@router.post('/mes/compensations/{compensation_id}/retry')
def retry_mes_compensation(compensation_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    row=db.execute(text("select * from t_int_mes_compensation_task where c_compensation_id=:id for update"), {'id':compensation_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在'})
    if row['c_status'] in ('closed','success'): raise HTTPException(409,detail={'code':'COMPENSATION_ALREADY_DONE','message':'补偿任务已完成'})
    settings=get_settings()
    if not settings.mes_base_url: raise HTTPException(503,detail={'code':'MES_NOT_CONFIGURED','message':'MES_BASE_URL 未配置'})
    headers={'Authorization':f'Bearer {settings.mes_api_token}'} if settings.mes_api_token else {}; status_url=settings.mes_status_url or settings.mes_base_url.rstrip('/')+'/api/v1/dispatch/status'
    accepted_ids=set()
    try:
        raw_ids=row.get('j_requested_task_ids') or []
        if isinstance(raw_ids,str):
            try: raw_ids=json.loads(raw_ids)
            except ValueError: raw_ids=[]
        requested_ids=set(raw_ids)
        if not requested_ids:
            payload=row.get('j_payload') or {}; requested_ids=set(payload.get('taskIds') or [])
        if not requested_ids:
            raise HTTPException(409,detail={'code':'COMPENSATION_TASK_SET_MISSING','message':'补偿任务缺少原始任务集合，禁止重试'})
        claimed=db.execute(text("update t_int_mes_compensation_task set c_status='running',c_owner_id=:owner,d_update_time=now() where c_compensation_id=:id and c_status in ('pending','failed','partial')"), {'id':compensation_id,'owner':user['sub']})
        if claimed.rowcount != 1:
            raise HTTPException(409,detail={'code':'COMPENSATION_CONCURRENT','message':'补偿任务正在被其他操作员处理'})
        with httpx.Client(timeout=settings.integration_timeout_seconds) as client: response=client.get(status_url,params={'batchId':row['c_batch_id']},headers=headers); response.raise_for_status(); payload=response.json() or {}
        items=payload.get('items') or []; accepted_ids=set()
        # 明确返回“未接收/空结果”时才允许安全补偿下发；查询失败不会走到这里。
        if not items:
            task_rows=db.execute(text("select c_task_id,c_order_id,c_order_process_id,c_resource_id,d_plan_start_time,d_plan_end_time,n_plan_quantity from t_aps_task_schedule_task where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'version':row['c_schedule_version_id'],'ids':list(requested_ids)}).mappings().all()
            if {x['c_task_id'] for x in task_rows} != requested_ids:
                raise HTTPException(409,detail={'code':'COMPENSATION_TASK_SET_CHANGED','message':'原批次任务集合已变化，禁止补偿下发'})
            dispatch={'batchId':row['c_batch_id'],'scheduleVersionId':row['c_schedule_version_id'],'tasks':[{'taskId':x['c_task_id'],'orderId':x['c_order_id'],'processId':x['c_order_process_id'],'resourceId':x['c_resource_id'],'quantity':float(x['n_plan_quantity'] or 0),'startTime':x['d_plan_start_time'].isoformat() if x['d_plan_start_time'] else None,'endTime':x['d_plan_end_time'].isoformat() if x['d_plan_end_time'] else None,'idempotencyKey':f"{row['c_batch_id']}:comp:{x['c_task_id']}"} for x in task_rows]}
            with httpx.Client(timeout=settings.integration_timeout_seconds) as client:
                response=client.post(settings.mes_base_url.rstrip('/')+'/api/v1/dispatch',json=dispatch,headers=headers); response.raise_for_status(); payload=response.json() or {}
            items=payload.get('items') or []
        returned={item.get('taskId') for item in items}
        counts={}
        for item in items: counts[item.get('taskId')]=counts.get(item.get('taskId'),0)+1
        duplicate_ids={tid for tid,count in counts.items() if count>1}
        unknown=returned-requested_ids; missing=requested_ids-returned
        invalid_status=[item.get('taskId') for item in items if item.get('status') not in ('success','accepted','failed','rejected')]
        if unknown: status='failed'; reason='MES 返回未知任务，未更新任何任务'
        elif duplicate_ids: status='failed'; reason=f'MES 重复返回任务结果：{sorted(duplicate_ids)}'
        elif invalid_status: status='failed'; reason='MES 返回非法任务状态'
        else:
            accepted_ids={item.get('taskId') for item in items if item.get('status') in ('success','accepted')}
            status='success' if accepted_ids==requested_ids else ('partial' if accepted_ids else ('pending' if not items else 'failed'))
            reason='MES 已确认接收' if status=='success' else ('MES 部分任务已接收' if status=='partial' else ('MES 尚未返回接收结果' if not items else 'MES 返回拒绝结果'))
        if accepted_ids:
            db.execute(text("update t_aps_task_schedule_task set c_task_status='dispatched',d_update_time=now() where c_schedule_version_id=:version and c_task_id=any(:ids) and c_task_id=any(:requested)"), {'version':row['c_schedule_version_id'],'ids':list(accepted_ids),'requested':list(requested_ids)})
            order_ids=db.execute(text("select distinct c_order_id from t_aps_task_schedule_task where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'version':row['c_schedule_version_id'],'ids':list(requested_ids)}).scalars().all()
            for order_id in order_ids:
                all_order=db.execute(text("select c_task_id from t_aps_task_schedule_task where c_schedule_version_id=:version and c_order_id=:order and c_task_id=any(:requested)"), {'version':row['c_schedule_version_id'],'order':order_id,'requested':list(requested_ids)}).scalars().all()
                order_status='dispatched' if set(all_order).issubset(accepted_ids) else ('partially_dispatched' if set(all_order)&accepted_ids else 'dispatch_failed')
                db.execute(text("update t_ord_base_production_order set c_order_status=:status,d_update_time=now() where c_order_id=:id"), {'id':order_id,'status':order_status})
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        status='failed'; reason=f'补偿查询失败：{exc.__class__.__name__}'
    db.execute(text("update t_int_mes_compensation_task set c_status=:status,c_reason=:reason,n_retry_count=n_retry_count+1,c_owner_id=:owner,d_last_attempt_time=now(),d_completed_time=case when :status='success' then now() else d_completed_time end,d_update_time=now() where c_compensation_id=:id"), {'id':compensation_id,'status':status,'reason':reason,'owner':user['sub']})
    if accepted_ids:
        # 批次可以是 partial，但任务级状态必须逐条记录。
        db.execute(text("update t_int_mes_dispatch_task set c_status='success',c_last_batch_id=:batch,n_retry_count=n_retry_count+1,d_confirmed_time=now(),d_update_time=now() where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'batch':row['c_batch_id'],'version':row['c_schedule_version_id'],'ids':list(accepted_ids)})
        rejected_ids=requested_ids-accepted_ids
        if rejected_ids:
            db.execute(text("update t_int_mes_dispatch_task set c_status=:status,c_last_batch_id=:batch,n_retry_count=n_retry_count+1,c_last_error=:error,d_update_time=now() where c_schedule_version_id=:version and c_task_id=any(:ids)"), {'status':'pending' if status=='pending' else 'failed','batch':row['c_batch_id'],'error':reason,'version':row['c_schedule_version_id'],'ids':list(rejected_ids)})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'MES_COMPENSATION_RETRY','mes_compensation',:id,cast(:after as jsonb),:result)"), {'log':new_id('audit'),'user':user['sub'],'id':compensation_id,'after':json.dumps({'status':status,'reason':reason},ensure_ascii=False),'result':'success' if status=='success' else 'failed'}); db.commit(); return {'compensationId':compensation_id,'status':status,'reason':reason}

@router.post('/erp/orders/sync')
def sync_orders(payload: dict, db: Session=Depends(get_db), user=Depends(get_current_user)):
    items=payload.get('items') or []; batch_id=str(payload.get('batchId') or new_id('erpbatch')); created=updated=ignored=excluded=0
    excluded_reasons={}
    # Node-RED、网关或人工重试可能重复提交同一批次。批次必须只处理一次；
    # 同一批次的请求内容变化则明确拒绝，避免旧结果被误当成新数据。
    request_hash=hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()
    idempotency_key=f'IF-ORD-001:{batch_id}'
    previous=db.execute(text("select j_request_summary,j_response_summary from t_int_log_interface_log where c_interface_no='IF-ORD-001' and c_idempotency_key=:key limit 1"), {'key':idempotency_key}).mappings().first()
    if previous:
        request_summary=previous['j_request_summary'] if isinstance(previous['j_request_summary'], dict) else json.loads(previous['j_request_summary'] or '{}')
        if request_summary.get('payloadHash') and request_summary['payloadHash'] != request_hash:
            raise HTTPException(409, detail={'code':ERP_ORDER_IDEMPOTENCY_PAYLOAD_CONFLICT,'message':'同一 batchId 的订单同步内容发生变化'})
        response=previous['j_response_summary'] if isinstance(previous['j_response_summary'], dict) else json.loads(previous['j_response_summary'] or '{}')
        return {**response, 'batchId':batch_id, 'duplicate':True}
    for item in items:
        oid=str(item.get('orderId') or item.get('order_id') or '')
        eligible, exclusion_reason = _order_sync_gate(item)
        if not eligible:
            # Keep the source fact and historical schedule intact, while
            # removing the order from the active production-pool view.
            if oid:
                exists=db.execute(text('select c_order_id from t_ord_base_production_order where c_order_id=:id'),{'id':oid}).scalar()
                source_time=_source_time(item.get('sourceUpdateTime')) if item.get('sourceUpdateTime') else None
                if exists:
                    if source_time is None:
                        # A source row without a timestamp is still an explicit
                        # closed/approved fact. Keep it out of the active pool;
                        # do not invent a source timestamp.
                        db.execute(text("update t_ord_base_production_order set c_order_status='source_excluded',d_update_time=now() where c_order_id=:id"), {'id': oid})
                    else:
                        current_time=db.execute(text('select d_source_update_time from t_ord_base_production_order where c_order_id=:id'),{'id':oid}).scalar()
                        if current_time is None or source_time > _source_time(current_time):
                            db.execute(text("update t_ord_base_production_order set c_order_status='source_excluded',d_source_update_time=:source,d_update_time=now() where c_order_id=:id"),{'id':oid,'source':source_time})
            excluded += 1
            reason_key=exclusion_reason or '不满足生产计划池同步条件'
            excluded_reasons[reason_key]=excluded_reasons.get(reason_key,0)+1
            continue
        due_value=item.get('plannedFinishTime') if 'plannedFinishTime' in item else item.get('customerDueTime')
        required={'orderId':item.get('orderId') or item.get('order_id'),'customerId':item.get('customerId'),'productId':item.get('productId'),'orderQuantity':item.get('orderQuantity'),'quantityUnit':item.get('quantityUnit'),'customerDueTime':due_value,'sourceUpdateTime':item.get('sourceUpdateTime'),'materialReadyStatus':item.get('materialReadyStatus')}
        missing=[name for name,value in required.items() if value is None or value=='']
        try:
            quantity=float(item.get('orderQuantity'))
        except (TypeError, ValueError):
            quantity=None
        if quantity is None or not math.isfinite(quantity) or quantity <= 0:
            missing.append('orderQuantity')
        if missing: raise HTTPException(status_code=422, detail={'code':'ERP_ORDER_INVALID','message':f'订单 {oid or "<unknown>"} 缺少必填字段: {missing}'})
        due_time=_source_time(due_value, error_code='ERP_ORDER_DUE_TIME_INVALID', message='customerDueTime 必须是带时区的 ISO-8601 时间')
        plan_start=_source_time(item.get('plannedStartTime'), error_code='ERP_ORDER_PLAN_START_INVALID', message='plannedStartTime 必须为 ISO-8601 时间') if item.get('plannedStartTime') else None
        plan_finish=due_time if 'plannedFinishTime' in item else None
        exists=db.execute(text('select c_order_id from t_ord_base_production_order where c_order_id=:id'),{'id':oid}).scalar()
        source_time=_source_time(item.get('sourceUpdateTime'))
        route=db.execute(text('''select c_route_id,c_route_code,j_route_data from t_mst_route_process_route
            where c_route_status='active' and c_product_id=:product order by c_route_version desc limit 1'''), {'product':item.get('productId')}).mappings().first()
        values={'id':oid,'no':item.get('orderNo',oid),'line':item.get('orderLineNo'),'customer':item.get('customerId'),'product':item.get('productId'),'qty':quantity,'unit':item.get('quantityUnit'),'due':due_time,'plan_start':plan_start,'plan_finish':plan_finish,'bill_type_code':item.get('billTypeCode') or None,'bill_type_name':item.get('billTypeName') or None,'has_plan_start':'plannedStartTime' in item,'has_plan_finish':'plannedFinishTime' in item,'material':item.get('materialReadyStatus'),'grade':current_customer_grade(db,item.get('customerId')),'source_time':source_time,'route_id':item.get('routeId') or (route or {}).get('c_route_id'),'route_code':item.get('routeCode') or (route or {}).get('c_route_code'),'spec':item.get('specification'),'material_code':item.get('materialCode'),'sales_order_no':item.get('salesOrderNo'),'remark':item.get('remark'),'order_type':item.get('orderType') or '普通订单'}
        if exists:
            current_time=db.execute(text('select d_source_update_time from t_ord_base_production_order where c_order_id=:id'),{'id':oid}).scalar()
            if current_time and values['source_time'] <= _source_time(current_time): ignored+=1; continue
            db.execute(text("update t_ord_base_production_order set c_order_no=:no,c_order_line_no=:line,c_customer_id=:customer,c_product_id=:product,n_order_quantity=:qty,c_quantity_unit=:unit,d_customer_due_time=:due,c_erp_bill_type_code=coalesce(:bill_type_code,c_erp_bill_type_code),c_erp_bill_type_name=coalesce(:bill_type_name,c_erp_bill_type_name),d_erp_plan_start_time=case when :has_plan_start then :plan_start else d_erp_plan_start_time end,d_erp_plan_finish_time=case when :has_plan_finish then :plan_finish else d_erp_plan_finish_time end,c_material_ready_status=:material,c_customer_grade_snapshot=coalesce(:grade,c_customer_grade_snapshot),c_route_id=coalesce(:route_id,c_route_id),c_route_code=coalesce(:route_code,c_route_code),c_specification=coalesce(:spec,c_specification),c_material_code=coalesce(:material_code,c_material_code),c_sales_order_no=coalesce(:sales_order_no,c_sales_order_no),c_order_remark=coalesce(:remark,c_order_remark),c_order_type=coalesce(:order_type,c_order_type),c_order_status=case when c_order_status='source_excluded' then 'pending_schedule' else c_order_status end,d_source_update_time=:source_time,d_update_time=now() where c_order_id=:id"),values); updated+=1
        else:
            db.execute(text("insert into t_ord_base_production_order (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,d_customer_due_time,c_material_ready_status,c_customer_grade_snapshot,c_route_id,c_route_code,c_specification,c_material_code,c_sales_order_no,c_order_remark,c_order_type,d_source_update_time,d_erp_plan_start_time,d_erp_plan_finish_time,c_erp_bill_type_code,c_erp_bill_type_name) values (:id,:no,:line,:customer,:product,:qty,:unit,:due,:material,:grade,:route_id,:route_code,:spec,:material_code,:sales_order_no,:remark,:order_type,:source_time,:plan_start,:plan_finish,:bill_type_code,:bill_type_name)"),values); created+=1
    response={'batchId':batch_id,'total':len(items),'created':created,'updated':updated,'ignored':ignored,'excluded':excluded,'excludedReasons':excluded_reasons,'status':'success'}
    db.execute(text("insert into t_int_log_interface_log (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary) values (:log,'IF-ORD-001','IN',:key,:batch,'success',200,0,cast(:req as jsonb),cast(:resp as jsonb))"),{'log':new_id('ilog'),'key':idempotency_key,'batch':batch_id,'req':json.dumps({'count':len(items),'payloadHash':request_hash},ensure_ascii=False),'resp':json.dumps(response,ensure_ascii=False)})
    db.commit(); return response

@router.post('/mes/receipts')
def mes_receipts(payload: dict, db: Session=Depends(get_db), user=Depends(get_current_user)):
    version_id=payload.get('scheduleVersionId'); batch_id=payload.get('batchId')
    if not version_id or not batch_id:
        raise HTTPException(422, detail={'code':'MES_RECEIPT_BOUNDARY_REQUIRED','message':'回执必须提供正式版本和 batchId'})
    version_status=db.execute(text('select c_schedule_status from t_aps_version_schedule_version where c_schedule_version_id=:id'), {'id':version_id}).scalar()
    if version_status != 'formal':
        raise HTTPException(409, detail={'code':'MES_RECEIPT_VERSION_NOT_FORMAL','message':'只有正式版本允许写入 MES 回执'})
    receipts=payload.get('items') or []; success=failed=0; protocol_errors=[]
    for item in receipts:
        receipt_key=str(item.get('idempotencyKey') or item.get('receiptId') or f"{payload.get('batchId','')}/{item.get('taskId','')}/{item.get('status','accepted')}")
        task_id=item.get('taskId'); status=item.get('status','accepted')
        stored_task_id=str(task_id or f'UNKNOWN:{receipt_key}')
        existing_receipt=db.execute(text("""select c_receipt_id,c_schedule_version_id,c_batch_id,c_task_id,c_status,c_external_task_id,
            n_http_status,c_reason from t_int_mes_receipt_fact where c_idempotency_key=:key"""), {'key':receipt_key}).mappings().first()
        if existing_receipt:
            same=(str(existing_receipt['c_schedule_version_id']) == str(version_id)
                and str(existing_receipt['c_batch_id']) == str(batch_id)
                and str(existing_receipt['c_task_id']) == stored_task_id
                and str(existing_receipt['c_status'] or '') == str('success' if item.get('status') in ('accepted','success','received') else 'failed')
                and str(existing_receipt['c_external_task_id'] or '') == str(item.get('externalTaskId') or '')
                and int(existing_receipt['n_http_status'] or 0) == int(item.get('httpStatus') or 0)
                and str(existing_receipt['c_reason'] or '') == str(item.get('reason') or ''))
            if same:
                continue
            protocol_errors.append({'taskId': task_id, 'reason': 'MES_IDEMPOTENCY_PAYLOAD_CONFLICT', 'code': 'MES_IDEMPOTENCY_PAYLOAD_CONFLICT'})
            failed += 1
            continue
        duplicate_task=db.execute(text("select c_receipt_id,c_idempotency_key from t_int_mes_receipt_fact where c_schedule_version_id=:version and c_batch_id=:batch and c_task_id=:task"), {'version':version_id,'batch':batch_id,'task':stored_task_id}).mappings().first()
        if duplicate_task:
            protocol_errors.append({'taskId':task_id,'reason':'同一版本批次任务已存在不同回执'})
            failed += 1
            continue
        task_row=db.execute(text("""select t.c_task_status,d.c_first_batch_id,d.c_last_batch_id from t_aps_task_schedule_task t
            join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
            left join t_int_mes_dispatch_task d on d.c_schedule_version_id=t.c_schedule_version_id and d.c_task_id=t.c_task_id
            where t.c_task_id=:task and t.c_schedule_version_id=:version"""), {'task':task_id,'version':version_id}).mappings().first() if task_id else None
        accepted=status in ('accepted','success','received')
        boundary_ok=bool(task_row and
            (batch_id == task_row['c_first_batch_id'] or batch_id == task_row['c_last_batch_id']))
        task_status='success' if accepted and boundary_ok and task_row and task_row['c_task_status'] not in ('completed','running') else 'failed'
        if not boundary_ok:
            protocol_errors.append({'taskId':task_id,'reason':'版本、批次或任务不属于同一下发边界'})
        if accepted and task_row and task_row['c_task_status'] in ('completed','running'):
            protocol_errors.append({'taskId':task_id,'reason':'运行中或已完成任务不能被回执标记为下发成功','code':'MES_TASK_STATE_CONFLICT'})
        if task_status == 'success':
            db.execute(text("update t_aps_task_schedule_task set c_task_status='dispatched',d_update_time=now() where c_task_id=:id and c_schedule_version_id=:version"),{'id':task_id,'version':version_id}); success += 1
            db.execute(text("update t_int_mes_dispatch_task set c_status='success',c_last_batch_id=:batch,d_confirmed_time=now(),d_update_time=now() where c_schedule_version_id=:version and c_task_id=:task"), {'batch':batch_id,'version':version_id,'task':task_id})
        else: failed += 1
        db.execute(text("""insert into t_int_mes_receipt_fact
            (c_receipt_id,c_schedule_version_id,c_batch_id,c_task_id,c_status,c_external_task_id,n_http_status,c_reason,c_idempotency_key,d_receipt_time)
            values(:id,:version,:batch,:task,:status,:external,:http,:reason,:key,:time)"""), {'id':str(item.get('receiptId') or new_id('receipt')),'version':version_id,'batch':batch_id,'task':stored_task_id,'status':task_status,'external':item.get('externalTaskId'),'http':item.get('httpStatus'),'reason':item.get('reason'),'key':receipt_key,'time':_source_time(item.get('receiptTime')) or datetime.now(timezone.utc)})
        db.execute(text("insert into t_int_log_interface_log (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary) values (:log,'IF-MES-004','IN',:key,:batch,:status,200,0,cast(:req as jsonb),cast(:resp as jsonb))"), {'log':new_id('ilog'),'key':receipt_key,'batch':payload.get('batchId'),'status':'success' if status in ('accepted','success') and task_id else 'failed','req':json.dumps(item,ensure_ascii=False,default=str),'resp':json.dumps({'taskId':task_id,'status':status},ensure_ascii=False)})
    aggregate=db.execute(text("""select count(*) total,
        count(*) filter (where c_status='success') ok,
        count(*) filter (where c_status='failed') bad,
        count(*) filter (where c_status in ('pending','running')) waiting
        from t_int_mes_receipt_fact where c_schedule_version_id=:version and c_batch_id=:batch"""), {'version':version_id,'batch':batch_id}).mappings().one()
    expected_count=db.execute(text("""select count(*) from t_int_mes_dispatch_task
        where c_schedule_version_id=:version and (c_first_batch_id=:batch or c_last_batch_id=:batch)"""), {'version':version_id,'batch':batch_id}).scalar() or 0
    if aggregate['waiting'] or (expected_count and aggregate['total'] < expected_count): batch_status='pending'
    elif aggregate['ok'] == aggregate['total'] and aggregate['total'] > 0: batch_status='success'
    elif aggregate['ok'] > 0: batch_status='partial'
    else: batch_status='failed'
    db.commit(); return {'batchId':batch_id,'scheduleVersionId':version_id,'status':batch_status,'total':len(receipts),'success':success,'failed':failed,'protocolErrors':protocol_errors}
