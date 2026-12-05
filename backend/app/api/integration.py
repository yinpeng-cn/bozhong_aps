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
from app.services.material_status import purchase_readiness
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
def logs(batch_id: str|None=None, db: Session=Depends(get_db), user=Depends(require_permission('INTERFACE_LOG_VIEW', action='read'))):
    scope_sql, scope_params = apply_interface_scope(db, user['sub'], 'INTERFACE_LOG_VIEW', action='read')
    rows=db.execute(text(f'select * from t_int_log_interface_log where ({scope_sql}) and (cast(:batch as text) is null or c_business_batch_id=:batch) order by d_request_time desc limit 100'), {**scope_params,'batch':batch_id}).mappings().all()
    return {'items':[dict(x) for x in rows]}

@router.post('/mes/push')
def push_mes(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    interface_value = payload.get('interfaceNo') or payload.get('interface') or payload.get('interfaceCode')
    if not scope_allows(db, user['sub'], 'MES_PUSH', action='write', scope_type='interface', scope_value=str(interface_value) if interface_value else None):
        raise HTTPException(403, detail={'code': 'DATA_SCOPE_DENIED', 'message': '当前用户无权操作该接口范围'})
    from app.services.mes_dispatch import push_mes as dispatch
    return dispatch(payload,db,user)

@router.get('/mes/compensations')
def list_mes_compensations(status: str|None=None, batch_id: str|None=None, compensation_id: str|None=None, db: Session=Depends(get_db), user=Depends(require_permission('MES_COMPENSATION_VIEW', action='read'))):
    scope_sql, scope_params = apply_interface_scope(db, user['sub'], 'MES_COMPENSATION_VIEW', action='read', column='c_interface_no')
    where=[f'({scope_sql})']; params=dict(scope_params)
    if batch_id:
        where.append('c_batch_id=:batch'); params['batch']=batch_id
    if compensation_id:
        where.append('c_compensation_id=:comp'); params['comp']=compensation_id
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

@router.get('/erp/orders/source-lines')
def tracked_source_lines(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    rows = db.execute(text("""select o.c_order_id as "orderId", o.c_order_no as "orderNo",
            o.n_order_quantity as "orderQuantity",
            exists(select 1 from t_mst_product_product p where p.c_product_id=o.c_product_id) as "hasProductMaster",
            o.c_order_line_no as "orderLineNo", o.c_product_id as "productId", o.c_sales_order_no as "salesOrderNo",
            coalesce(o.c_erp_source_header,split_part(o.c_order_id,'-',1)) as "sourceHeaderId",
            o.c_erp_source_entry as "sourceEntryId",
            not o.b_source_excluded or exists(select 1 from t_aps_task_schedule_task t join t_aps_version_schedule_version v using(c_schedule_version_id)
                where t.c_order_id=o.c_order_id and v.c_schedule_status='formal') or
            exists(select 1 from t_int_mes_dispatch_task d join t_aps_task_schedule_task t using(c_task_id)
                where t.c_order_id=o.c_order_id) as tracked
        from t_ord_base_production_order o where o.c_erp_source_header is not null
            or o.c_order_id ~ '^[0-9]+-'""")).mappings()
    return {'items': list(rows)}


_ERP_ORDER_WRITE_ROWS = """jsonb_to_recordset(cast(:rows as jsonb)) as incoming(
    id text, no text, line text, customer text, product text, qty numeric, unit text,
    due timestamptz, order_time timestamptz, plan_start timestamptz, plan_finish timestamptz,
    bill_type_code text, bill_type_name text, has_plan_start boolean, has_plan_finish boolean,
    material text, grade text, source_time timestamptz, route_id text, route_code text, spec text,
    material_code text, sales_order_no text, remark text, source_metadata jsonb, order_type text,
    explicit_active boolean, header text, entry text, purchase_materials jsonb, purchase_arrival timestamptz
)"""

_ERP_ORDER_UPDATE = text(f"""
    update t_ord_base_production_order as o set
        c_order_no=incoming.no,c_order_line_no=incoming.line,c_customer_id=incoming.customer,
        c_product_id=incoming.product,n_order_quantity=incoming.qty,c_quantity_unit=incoming.unit,
        d_customer_due_time=incoming.due,d_order_time=coalesce(incoming.order_time,o.d_order_time),
        c_erp_bill_type_code=coalesce(incoming.bill_type_code,o.c_erp_bill_type_code),
        c_erp_bill_type_name=coalesce(incoming.bill_type_name,o.c_erp_bill_type_name),
        d_erp_plan_start_time=case when incoming.has_plan_start then incoming.plan_start else o.d_erp_plan_start_time end,
        d_erp_plan_finish_time=case when incoming.has_plan_finish then incoming.plan_finish else o.d_erp_plan_finish_time end,
        j_purchase_materials=coalesce(incoming.purchase_materials,o.j_purchase_materials),
        d_expected_arrival_time=case when incoming.purchase_materials is not null and not o.b_material_exception_active
                                     then incoming.purchase_arrival else o.d_expected_arrival_time end,
        c_material_ready_status=case when o.b_material_exception_active then o.c_material_ready_status
                                     when incoming.purchase_materials is not null then incoming.material
                                     when o.j_purchase_materials is not null then o.c_material_ready_status
                                     when o.c_material_ready_status in ('READY','齐套','已齐套')
                                     then o.c_material_ready_status else incoming.material end,
        c_customer_grade_snapshot=coalesce(incoming.grade,o.c_customer_grade_snapshot),
        c_route_id=coalesce(incoming.route_id,o.c_route_id),c_route_code=coalesce(incoming.route_code,o.c_route_code),
        c_specification=coalesce(incoming.spec,o.c_specification),
        c_material_code=coalesce(incoming.material_code,o.c_material_code),
        c_sales_order_no=coalesce(incoming.sales_order_no,o.c_sales_order_no),
        c_order_remark=coalesce(incoming.remark,o.c_order_remark),
        j_route_snapshot=coalesce(o.j_route_snapshot,'{{}}'::jsonb)||incoming.source_metadata,
        c_order_type=coalesce(incoming.order_type,o.c_order_type),
        c_source_exclusion_reason=case when not incoming.explicit_active
            and o.c_order_status in ('completed','source_excluded') then o.c_source_exclusion_reason else null end,
        b_source_excluded=(not incoming.explicit_active and o.c_order_status in ('completed','source_excluded')),
        b_locked=case when incoming.explicit_active and o.c_order_status in ('completed','source_excluded')
                      then false else o.b_locked end,
        c_order_status=case when incoming.explicit_active and o.c_order_status in ('source_excluded','completed')
                            then 'pending_schedule' else o.c_order_status end,
        c_erp_source_header=coalesce(incoming.header,o.c_erp_source_header),
        c_erp_source_entry=coalesce(incoming.entry,o.c_erp_source_entry),
        d_source_update_time=incoming.source_time,d_update_time=now()
    from {_ERP_ORDER_WRITE_ROWS} where o.c_order_id=incoming.id
""")

_ERP_ORDER_INSERT = text(f"""
    insert into t_ord_base_production_order (
        c_order_id,c_order_no,c_order_line_no,c_customer_id,c_product_id,n_order_quantity,c_quantity_unit,
        d_customer_due_time,d_order_time,c_material_ready_status,c_customer_grade_snapshot,
        c_route_id,c_route_code,c_specification,c_material_code,c_sales_order_no,c_order_remark,
        j_route_snapshot,c_order_type,d_source_update_time,d_erp_plan_start_time,d_erp_plan_finish_time,
        c_erp_bill_type_code,c_erp_bill_type_name,c_erp_source_header,c_erp_source_entry,j_purchase_materials,d_expected_arrival_time
    )
    select id,no,line,customer,product,qty,unit,due,order_time,material,grade,route_id,route_code,spec,
        material_code,sales_order_no,remark,source_metadata,order_type,source_time,plan_start,plan_finish,
        bill_type_code,bill_type_name,header,entry,purchase_materials,purchase_arrival
    from {_ERP_ORDER_WRITE_ROWS}
""")


def _snapshot_order_lookup(db, items):
    """Read timestamps and identities in one query for a table-locked snapshot."""
    incoming = []
    keys = set()
    for item in items:
        if 'identityReview' in item:
            continue
        order_id = str(item.get('orderId') or item.get('order_id') or '')
        header, entry = item.get('sourceHeaderId'), item.get('sourceEntryId')
        key = (str(header), str(entry)) if header and entry else (None, None)
        if key[1]:
            # The incremental importer handles repeated source keys in input order.
            if key in keys:
                return None
            keys.add(key)
        incoming.append({'id': order_id, 'header': key[0], 'entry': key[1],
                         'no': item.get('orderNo', order_id), 'line': item.get('orderLineNo')})
    rows = db.execute(text("""
        select incoming.id,o.c_order_id,o.d_source_update_time,
            (o.c_erp_source_entry is not null
                and (o.c_erp_source_header,o.c_erp_source_entry)<>(incoming.header,incoming.entry))
            or (owner.c_order_id is not null and owner.c_order_id<>incoming.id) as collision,
            slot.c_order_id<>incoming.id as line_occupied
        from jsonb_to_recordset(cast(:rows as jsonb)) as incoming(id text,header text,entry text,no text,line text)
        left join t_ord_base_production_order o on o.c_order_id=incoming.id
        left join t_ord_base_production_order owner on owner.c_erp_source_header=incoming.header
            and owner.c_erp_source_entry=incoming.entry
        left join t_ord_base_production_order slot on slot.c_order_no=incoming.no
            and slot.c_order_line_no=incoming.line
    """), {'rows': json.dumps(incoming)}).mappings().all()
    # Renumbering can move one line out of the way of another. Keep the original
    # payload order for that case so the unique document/line key stays valid.
    if any(row['line_occupied'] for row in rows):
        return None
    return {row['id']: row for row in rows}


def _write_erp_order_rows(db, statement, rows):
    for start in range(0, len(rows), 1000):
        db.execute(statement, {'rows': json.dumps(rows[start:start + 1000], ensure_ascii=False, default=str)})


@router.post('/erp/orders/sync')
def sync_orders(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    return merge_erp_orders(payload, db)


def merge_erp_orders(payload: dict, db: Session, *, snapshot_locked: bool = False):
    items=payload.get('items') or []; batch_id=str(payload.get('batchId') or new_id('erpbatch')); created=updated=ignored=excluded=0
    excluded_reasons={}
    # Node-RED、网关或人工重试可能重复提交同一批次。批次必须只处理一次；
    # 同一批次的请求内容变化则明确拒绝，避免旧结果被误当成新数据。
    request_hash=hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(',', ':')).encode()).hexdigest()
    idempotency_key=f'IF-ORD-001:{batch_id}'
    db.execute(text("select pg_advisory_xact_lock(hashtext('aps:erp-order-lines'))"))
    previous=db.execute(text("select j_request_summary,j_response_summary from t_int_log_interface_log where c_interface_no='IF-ORD-001' and c_idempotency_key=:key limit 1"), {'key':idempotency_key}).mappings().first()
    if previous:
        request_summary=previous['j_request_summary'] if isinstance(previous['j_request_summary'], dict) else json.loads(previous['j_request_summary'] or '{}')
        if request_summary.get('payloadHash') and request_summary['payloadHash'] != request_hash:
            raise HTTPException(409, detail={'code':ERP_ORDER_IDEMPOTENCY_PAYLOAD_CONFLICT,'message':'同一 batchId 的订单同步内容发生变化'})
        response=previous['j_response_summary'] if isinstance(previous['j_response_summary'], dict) else json.loads(previous['j_response_summary'] or '{}')
        return {**response, 'batchId':batch_id, 'duplicate':True}
    review = []
    window = erp_order_window(_source_time(payload.get('sourceUpdatedAt')) or datetime.now(timezone.utc))
    product_ids = sorted({str(item['productId']) for item in items if item.get('productId')})
    routes = {}
    if product_ids:
        route_rows = db.execute(text("""select distinct on (product) product,c_route_id,c_route_code from (
            select r.c_product_id as product,r.c_route_id,r.c_route_code,r.c_route_version,false as mapped
              from t_mst_route_process_route r where r.c_route_status='active' and r.c_product_id=any(:products)
            union all
            select m.c_product_id,r.c_route_id,r.c_route_code,r.c_route_version,true
              from t_mst_product_schedule_route m join t_mst_route_process_route r using(c_route_id)
              where r.c_route_status='active' and m.c_product_id=any(:products)
            ) candidates order by product,mapped desc,c_route_version desc,c_route_id"""),
            {'products': product_ids}).mappings()
        routes = {row['product']:row for row in route_rows}
    customer_grades = {}
    lookup = _snapshot_order_lookup(db, items) if snapshot_locked else None
    updates, inserts = [], []
    for item in items:
        oid=str(item.get('orderId') or item.get('order_id') or '')
        if 'identityReview' in item:
            review.append({'orderId': oid, 'orderNo': item.get('orderNo'), 'entries': item['identityReview']})
            if item.get('purchaseIdentityUnresolved') and item.get('membershipOnly'):
                db.execute(text("""update t_ord_base_production_order set j_purchase_materials='[]'::jsonb,
                    c_material_ready_status=case when b_material_exception_active then c_material_ready_status else 'UNKNOWN' end,
                    d_expected_arrival_time=case when b_material_exception_active then d_expected_arrival_time end,
                    d_update_time=now()
                    where c_order_id=:id and c_erp_source_entry is null and j_purchase_materials is null
                      and (d_source_update_time is null or d_source_update_time<=:source)"""),
                    {'id':oid, 'source':_source_time(item.get('sourceUpdateTime'))})
            ignored += 1
            continue
        header, entry = item.get('sourceHeaderId'), item.get('sourceEntryId')
        if bool(header) != bool(entry):
            raise HTTPException(422, detail={'code':'ERP_LINE_INVALID','message':'源单头和明细标识必须同时提供'})
        if lookup is not None:
            collision = lookup[oid]['collision']
        elif entry:
            collision = db.execute(text('''select 1 from t_ord_base_production_order where
                (c_order_id=:id and c_erp_source_entry is not null and
                    (c_erp_source_header,c_erp_source_entry)<>(:header,:entry))
                or (c_order_id<>:id and (c_erp_source_header,c_erp_source_entry)=(:header,:entry))'''),
                {'id':oid,'header':str(header),'entry':str(entry)}).scalar()
        else:
            collision = False
        if collision:
            raise HTTPException(409, detail={'code':'ERP_LINE_CONFLICT','message':f'订单行 {oid} 的源标识已变化，请核对'})
        eligible, exclusion_reason = _order_sync_gate(item, window=window)
        business_status = _erp_order_business_status(item)
        # Keep ERP metadata separate from the user's free-form remark. The
        # plan-pool response combines the two in its existing remark column.
        source_metadata = {'erpBusinessStatus': business_status} if business_status else {}
        if 'imposition' in item:
            imposition = item['imposition']
            if imposition is not None and (not isinstance(imposition, dict)
                    or not isinstance(imposition.get('processFlags', {}), dict)
                    or not isinstance(imposition.get('denominators', []), list)):
                raise HTTPException(422, detail={'code':'ERP_IMPOSITION_INVALID',
                    'message':f'订单 {oid} 的拼版数据格式无效'})
            source_metadata['erpImposition'] = imposition
        if not eligible or item.get('membershipOnly') is True or item.get('statusOnly'):
            changed = 0
            if oid:
                source_time = _source_time(item.get('sourceUpdateTime'))
                changed = db.execute(text("""
                    update t_ord_base_production_order
                       set c_source_exclusion_reason=case when :terminal then :reason when :status_only then c_source_exclusion_reason
                               when not :explicit_active and c_order_status in ('completed','source_excluded') then c_source_exclusion_reason
                               else :reason end,
                           b_locked=case when :explicit_active and c_order_status in ('completed','source_excluded') then false else b_locked end,
                           b_source_excluded=case when not :explicit_active and c_order_status in ('completed','source_excluded') then true when :status_only and not :terminal then b_source_excluded else :excluded end,
                           c_erp_source_header=coalesce(:header,c_erp_source_header), c_erp_source_entry=coalesce(:entry,c_erp_source_entry),
                           d_plan_released_at=case when :terminal and coalesce(j_route_snapshot->>'erpBusinessStatus','') not in
                               ('完工','已完工','结案','结算') then clock_timestamp() else d_plan_released_at end,
                           c_order_status=case when :finished then 'completed' when :terminal then 'source_excluded'
                               when :explicit_active and c_order_status in ('completed','source_excluded') then 'pending_schedule'
                               else c_order_status end,
                           d_source_update_time=coalesce(cast(:source as timestamptz),d_source_update_time),
                           j_route_snapshot=coalesce(j_route_snapshot,'{}'::jsonb)||cast(:metadata as jsonb),
                           d_update_time=now()
                     where c_order_id=:id and (
                        d_source_update_time is null
                        or d_source_update_time < cast(:source as timestamptz))
                """), {'reason':business_status if business_status in ('已完工','结案','结算') else exclusion_reason,'id':oid,'excluded':not eligible,'terminal':business_status in ('已完工','结案','结算'),
                    'finished':business_status=='已完工','explicit_active':business_status in ('计划','计划确认','下达','开工'),
                    'status_only':bool(item.get('statusOnly')), 'header':header,'entry':entry,'source':source_time,'metadata':json.dumps(source_metadata)}).rowcount
            if changed and business_status in ('已完工','结案','结算'):
                db.execute(text('''insert into t_aps_released_task_segment
                    select t.c_task_id,o.d_plan_released_at from t_aps_task_schedule_task t
                    join t_aps_version_schedule_version v using(c_schedule_version_id)
                    join t_ord_base_production_order o using(c_order_id)
                    where t.c_order_id=:id and v.c_schedule_status='formal' and t.c_task_status<>'cancelled'
                    and t.d_plan_start_time<o.d_plan_released_at and t.d_plan_end_time>o.d_plan_released_at
                    on conflict do nothing'''),{'id':oid})
            if eligible:
                updated += changed
                ignored += 1 - changed
            else:
                excluded += 1
                reason_key=exclusion_reason or '不满足生产计划池同步条件'
                excluded_reasons[reason_key]=excluded_reasons.get(reason_key,0)+1
            continue
        due_value=item.get('plannedFinishTime') if 'plannedFinishTime' in item else item.get('customerDueTime')
        required={'orderId':item.get('orderId') or item.get('order_id'),'productId':item.get('productId'),'orderQuantity':item.get('orderQuantity'),'quantityUnit':item.get('quantityUnit'),'customerDueTime':due_value,'sourceUpdateTime':item.get('sourceUpdateTime'),'materialReadyStatus':item.get('materialReadyStatus')}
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
        if lookup is None:
            existing = db.execute(text('select c_order_id,d_source_update_time from t_ord_base_production_order where c_order_id=:id'),
                                  {'id': oid}).mappings().first()
        else:
            existing = lookup[oid] if lookup[oid]['c_order_id'] is not None else None
        source_time=_source_time(item.get('sourceUpdateTime'))
        if existing is not None and existing['d_source_update_time'] and source_time <= _source_time(existing['d_source_update_time']):
            ignored += 1
            continue
        route = routes.get(str(item['productId']))
        # The existing order schema stores absent ERP customer codes as empty text.
        customer = str(item.get('customerId') or '').strip()
        if customer not in customer_grades:
            customer_grades[customer] = current_customer_grade(db,customer)
        values = {
            'id': oid, 'no': item.get('orderNo', oid), 'line': item.get('orderLineNo'),
            'customer': customer, 'product': item.get('productId'), 'qty': quantity,
            'unit': item.get('quantityUnit'), 'due': due_time, 'order_time': erp_order_time(item.get('orderTime')),
            'plan_start': plan_start, 'plan_finish': plan_finish,
            'bill_type_code': item.get('billTypeCode') or None, 'bill_type_name': item.get('billTypeName') or None,
            'has_plan_start': 'plannedStartTime' in item, 'has_plan_finish': 'plannedFinishTime' in item,
            'material': item.get('materialReadyStatus'), 'grade': customer_grades[customer],
            'source_time': source_time, 'route_id': item.get('routeId') or (route or {}).get('c_route_id'),
            'route_code': item.get('routeCode') or (route or {}).get('c_route_code'), 'spec': item.get('specification'),
            'material_code': item.get('materialCode'), 'sales_order_no': item.get('salesOrderNo'),
            'remark': item.get('remark'), 'source_metadata': source_metadata,
            'order_type': item.get('orderType') or '普通订单',
            'explicit_active': business_status in ('计划','计划确认','下达','开工'),
            'header': str(header) if entry else None, 'entry': str(entry) if entry else None,
        }
        if 'purchaseMaterials' in item:
            try:
                materials = item['purchaseMaterials']
                if not isinstance(materials, list):
                    raise ValueError('用料清单必须是数组')
                readiness = purchase_readiness(materials)
            except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
                raise HTTPException(422, detail={'code':'ERP_PURCHASE_MATERIAL_INVALID',
                                                 'message':f'订单 {oid} 的采购明细无效'}) from exc
            values.update(purchase_materials=materials, material=readiness['status'],
                          purchase_arrival=readiness['expectedArrivalTime'])
        if existing is not None:
            updated += 1
            if lookup is None:
                _write_erp_order_rows(db, _ERP_ORDER_UPDATE, [values])
            else:
                updates.append(values)
        else:
            created += 1
            if lookup is None:
                _write_erp_order_rows(db, _ERP_ORDER_INSERT, [values])
            else:
                inserts.append(values)
    _write_erp_order_rows(db, _ERP_ORDER_UPDATE, updates)
    _write_erp_order_rows(db, _ERP_ORDER_INSERT, inserts)
    response={'identityReview':review,'batchId':batch_id,'total':len(items),'created':created,'updated':updated,'ignored':ignored,'excluded':excluded,'excludedReasons':excluded_reasons,'status':'success'}
    db.execute(text("insert into t_int_log_interface_log (c_log_id,c_interface_no,c_direction,c_idempotency_key,c_business_batch_id,c_request_status,n_http_status,n_retry_count,j_request_summary,j_response_summary) values (:log,'IF-ORD-001','IN',:key,:batch,'success',200,0,cast(:req as jsonb),cast(:resp as jsonb))"),{'log':new_id('ilog'),'key':idempotency_key,'batch':batch_id,'req':json.dumps({'count':len(items),'payloadHash':request_hash},ensure_ascii=False),'resp':json.dumps(response,ensure_ascii=False)})
    db.commit(); return response

@router.post('/mes/receipts')
def mes_receipts(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MES_PUSH'))):
    from app.services.mes_dispatch import mes_receipts as receive
    return receive(payload,db,user)
