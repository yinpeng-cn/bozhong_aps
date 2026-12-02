from fastapi import APIRouter, Depends, HTTPException
from datetime import datetime, timezone
import json
import hashlib
import math
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.services.adoption_baseline import lock_plan_writer
from app.security import get_current_user, require_permission, apply_interface_scope, scope_allows
from app.services.ids import new_id
from app.services.customer_grade import current_customer_grade
from app.services.order_window import erp_order_time, erp_order_window
from app.services.error_codes import ERP_ORDER_IDEMPOTENCY_PAYLOAD_CONFLICT
from app.api.integration_sync import _erp_order_business_status, _order_sync_gate

router=APIRouter(prefix='/integration',tags=['integration'],dependencies=[Depends(lock_plan_writer)])

def _source_time(value, *, error_code='INVALID_SOURCE_UPDATE_TIME', message='sourceUpdateTime 必须是 ISO-8601 时间'):
    if value is None: return None
    if isinstance(value, datetime): return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        parsed=datetime.fromisoformat(str(value).replace('Z','+00:00'))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        raise HTTPException(422, detail={'code':error_code,'message':message})

@router.post('/mes/events')
def mes_event(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    """接收已下发任务的执行事实；候选/未下发任务拒绝，两个事件入口共享幂等与完成处理。"""
    from app.services.mes_execution import receive_mes_event
    result=receive_mes_event(payload,db,user)
    db.commit()
    return result

@router.get('/logs')
def logs(db: Session=Depends(get_db), user=Depends(require_permission('INTERFACE_LOG_VIEW', action='read'))):
    scope_sql, scope_params = apply_interface_scope(db, user['sub'], 'INTERFACE_LOG_VIEW', action='read')
    rows=db.execute(text(f'select * from t_int_log_interface_log where {scope_sql} order by d_request_time desc limit 100'), scope_params).mappings().all()
    return {'items':[dict(x) for x in rows]}

@router.post('/mes/push')
def push_mes(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    interface_value = payload.get('interfaceNo') or payload.get('interface') or payload.get('interfaceCode')
    if not scope_allows(db, user['sub'], 'MES_PUSH', action='write', scope_type='interface', scope_value=str(interface_value) if interface_value else None):
        raise HTTPException(403, detail={'code': 'DATA_SCOPE_DENIED', 'message': '当前用户无权操作该接口范围'})
    from app.services.mes_dispatch import push_mes as dispatch
    return dispatch(payload,db,user)

@router.get('/mes/compensations')
def list_mes_compensations(status: str|None=None, db: Session=Depends(get_db), user=Depends(require_permission('MES_COMPENSATION_VIEW', action='read'))):
    scope_sql, scope_params = apply_interface_scope(db, user['sub'], 'MES_COMPENSATION_VIEW', action='read', column='c_interface_no')
    where=[scope_sql]; params=dict(scope_params)
    if status:
        where.append('c_status=:status'); params['status']=status
    rows=db.execute(text(f"select * from t_int_mes_compensation_task where {' and '.join(where)} order by d_create_time desc"), params).mappings().all()
    return {'items':[dict(row) for row in rows]}

@router.post('/mes/compensations/{compensation_id}/close')
def close_mes_compensation(compensation_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MES_COMPENSATION_RETRY'))):
    row=db.execute(text("select c_status,c_interface_no from t_int_mes_compensation_task where c_compensation_id=:id for update"), {'id':compensation_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在'})
    if not scope_allows(db, user['sub'], 'MES_COMPENSATION_RETRY', action='write', scope_type='interface', scope_value=str(row.get('c_interface_no') or 'IF-MES-003')):
        raise HTTPException(403, detail={'code':'DATA_SCOPE_DENIED','message':'当前用户无权操作该接口范围'})
    current=row['c_status']
    if current != 'success': raise HTTPException(409,detail={'code':'COMPENSATION_NOT_CONFIRMED','message':'只有 MES 已确认接收的补偿任务才能关闭'})
    result=db.execute(text("update t_int_mes_compensation_task set c_status='closed',c_owner_id=:owner,d_completed_time=now(),d_update_time=now() where c_compensation_id=:id and c_status='success'"), {'id':compensation_id,'owner':user['sub']})
    if result.rowcount != 1: raise HTTPException(404,detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在或已关闭'})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'MES_COMPENSATION_CLOSE','mes_compensation',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':compensation_id,'after':json.dumps({'status':'closed'})}); db.commit(); return {'compensationId':compensation_id,'status':'closed'}

@router.post('/mes/compensations/{compensation_id}/retry')
def retry_mes_compensation(compensation_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MES_COMPENSATION_RETRY'))):
    interface_no=db.execute(text("select c_interface_no from t_int_mes_compensation_task where c_compensation_id=:id"), {'id':compensation_id}).scalar()
    if interface_no is None:
        raise HTTPException(404, detail={'code':'COMPENSATION_NOT_FOUND','message':'补偿任务不存在'})
    if not scope_allows(db, user['sub'], 'MES_COMPENSATION_RETRY', action='write', scope_type='interface', scope_value=str(interface_no or 'IF-MES-003')):
        raise HTTPException(403, detail={'code':'DATA_SCOPE_DENIED','message':'当前用户无权操作该接口范围'})
    from app.services.mes_dispatch import retry_mes_compensation as retry
    return retry(compensation_id,db,user)

@router.post('/erp/orders/sync')
def sync_orders(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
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
    window = erp_order_window(_source_time(payload.get('sourceUpdatedAt')) or datetime.now(timezone.utc))
    for item in items:
        oid=str(item.get('orderId') or item.get('order_id') or '')
        eligible, exclusion_reason = _order_sync_gate(item, window=window)
        business_status = _erp_order_business_status(item)
        # Keep ERP metadata separate from the user's free-form remark. The
        # plan-pool response combines the two in its existing remark column.
        source_metadata = json.dumps({'erpBusinessStatus': business_status} if business_status else {})
        if not eligible or item.get('membershipOnly') is True:
            changed = 0
            if oid:
                source_time = _source_time(item.get('sourceUpdateTime'))
                changed = db.execute(text("""
                    update t_ord_base_production_order
                       set b_source_excluded=:excluded,
                           c_order_status=case when not :excluded and c_order_status='source_excluded'
                                               then 'pending_schedule' else c_order_status end,
                           d_source_update_time=coalesce(cast(:source as timestamptz),d_source_update_time),
                           j_route_snapshot=coalesce(j_route_snapshot,'{}'::jsonb)||cast(:metadata as jsonb),
                           d_update_time=now()
                     where c_order_id=:id and (
                        cast(:source as timestamptz) is null or d_source_update_time is null
                        or d_source_update_time < cast(:source as timestamptz))
                """), {'id':oid,'excluded':not eligible,'source':source_time,'metadata':source_metadata}).rowcount
            if eligible:
                updated += changed
                ignored += 1 - changed
            else:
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
        values={'id':oid,'no':item.get('orderNo',oid),'line':item.get('orderLineNo'),'customer':item.get('customerId'),'product':item.get('productId'),'qty':quantity,'unit':item.get('quantityUnit'),'due':due_time,'order_time':erp_order_time(item.get('orderTime')),'plan_start':plan_start,'plan_finish':plan_finish,'bill_type_code':item.get('billTypeCode') or None,'bill_type_name':item.get('billTypeName') or None,'has_plan_start':'plannedStartTime' in item,'has_plan_finish':'plannedFinishTime' in item,'material':item.get('materialReadyStatus'),'grade':current_customer_grade(db,item.get('customerId')),'source_time':source_time,'route_id':item.get('routeId') or (route or {}).get('c_route_id'),'route_code':item.get('routeCode') or (route or {}).get('c_route_code'),'spec':item.get('specification'),'material_code':item.get('materialCode'),'sales_order_no':item.get('salesOrderNo'),'remark':item.get('remark'),'source_metadata':source_metadata,'order_type':item.get('orderType') or '普通订单'}
        if exists:
            current_time=db.execute(text('select d_source_update_time from t_ord_base_production_order where c_order_id=:id'),{'id':oid}).scalar()
            if current_time and values['source_time'] <= _source_time(current_time): ignored+=1; continue
            db.execute(text("update t_ord_base_production_order set c_order_no=:no,c_order_line_no=:line,c_customer_id=:customer,c_product_id=:product,n_order_quantity=:qty,c_quantity_unit=:unit,d_customer_due_time=:due,d_order_time=coalesce(:order_time,d_order_time),c_erp_bill_type_code=coalesce(:bill_type_code,c_erp_bill_type_code),c_erp_bill_type_name=coalesce(:bill_type_name,c_erp_bill_type_name),d_erp_plan_start_time=case when :has_plan_start then :plan_start else d_erp_plan_start_time end,d_erp_plan_finish_time=case when :has_plan_finish then :plan_finish else d_erp_plan_finish_time end,c_material_ready_status=case when c_material_ready_status in ('READY','齐套','已齐套') then c_material_ready_status else :material end,c_customer_grade_snapshot=coalesce(:grade,c_customer_grade_snapshot),c_route_id=coalesce(:route_id,c_route_id),c_route_code=coalesce(:route_code,c_route_code),c_specification=coalesce(:spec,c_specification),c_material_code=coalesce(:material_code,c_material_code),c_sales_order_no=coalesce(:sales_order_no,c_sales_order_no),c_order_remark=coalesce(:remark,c_order_remark),j_route_snapshot=coalesce(j_route_snapshot,'{}'::jsonb)||cast(:source_metadata as jsonb),c_order_type=coalesce(:order_type,c_order_type),b_source_excluded=false,c_order_status=case when c_order_status='source_excluded' then 'pending_schedule' else c_order_status end,d_source_update_time=:source_time,d_update_time=now() where c_order_id=:id"),values); updated+=1
        else:
            db.execute(text("insert into t_ord_base_production_order (c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,d_customer_due_time,d_order_time,c_material_ready_status,c_customer_grade_snapshot,c_route_id,c_route_code,c_specification,c_material_code,c_sales_order_no,c_order_remark,j_route_snapshot,c_order_type,d_source_update_time,d_erp_plan_start_time,d_erp_plan_finish_time,c_erp_bill_type_code,c_erp_bill_type_name) values (:id,:no,:line,:customer,:product,:qty,:unit,:due,:order_time,:material,:grade,:route_id,:route_code,:spec,:material_code,:sales_order_no,:remark,cast(:source_metadata as jsonb),:order_type,:source_time,:plan_start,:plan_finish,:bill_type_code,:bill_type_name)"),values); created+=1
    response={'batchId':batch_id,'total':len(items),'created':created,'updated':updated,'ignored':ignored,'excluded':excluded,'excludedReasons':excluded_reasons,'status':'success'}
    db.execute(text("insert into t_int_log_interface_log (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary) values (:log,'IF-ORD-001','IN',:key,:batch,'success',200,0,cast(:req as jsonb),cast(:resp as jsonb))"),{'log':new_id('ilog'),'key':idempotency_key,'batch':batch_id,'req':json.dumps({'count':len(items),'payloadHash':request_hash},ensure_ascii=False),'resp':json.dumps(response,ensure_ascii=False)})
    db.commit(); return response

@router.post('/mes/receipts')
def mes_receipts(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from app.services.mes_dispatch import mes_receipts as receive
    return receive(payload,db,user)
