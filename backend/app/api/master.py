from fastapi import APIRouter, Depends, HTTPException, Query
import json
from datetime import datetime, timezone
from sqlalchemy.exc import IntegrityError
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.workshop_binding import WORKSHOPS, validate_scope, normalize_resource_capability, resolve_process_codes, process_workshops, as_list, valid_workshop, workshop_options
from app.services.duration import CANONICAL_DURATION_UNIT, duration_to_minutes

router=APIRouter(prefix='/aps',tags=['master-data'])

@router.get('/customers')
def customers(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('select c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_grade_effective_time,b_enabled from t_mst_customer_customer order by c_customer_code')).mappings().all(); return {'items':[dict(x) for x in rows]}

@router.post('/customers/{customer_id}/grade')
def update_customer_grade(customer_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    grade=str(payload.get('grade') or '').upper()
    if grade not in {'S','A','B','C'}: raise HTTPException(422, detail={'code':'INVALID_CUSTOMER_GRADE','message':'客户等级必须为 S/A/B/C'})
    before=db.execute(text('select c_customer_id,c_customer_code,c_customer_name,c_customer_grade from t_mst_customer_customer where c_customer_id=:id or c_customer_code=:id limit 1'), {'id':customer_id}).mappings().first()
    if not before:
        db.execute(text("insert into t_mst_customer_customer (c_customer_id,c_customer_code,c_customer_name,c_customer_grade,d_grade_effective_time) values (:id,:code,:name,:grade,now())"), {'id':customer_id,'code':customer_id,'name':payload.get('customerName',customer_id),'grade':grade})
        before={'c_customer_id':customer_id,'c_customer_code':customer_id,'c_customer_name':payload.get('customerName',customer_id),'c_customer_grade':None}
    db.execute(text('update t_mst_customer_customer set c_customer_grade=:grade,d_grade_effective_time=now(),d_update_time=now() where c_customer_id=:id or c_customer_code=:id'), {'id':customer_id,'grade':grade})
    db.execute(text("insert into t_aud_log_operation_log (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values (:log,:user,'CUSTOMER_GRADE_UPDATE','customer',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':customer_id,'before':json.dumps(dict(before),default=str),'after':json.dumps({'grade':grade})})
    db.commit(); return {'customerId':customer_id,'grade':grade,'status':'saved'}

@router.get('/products')
def products(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select p.c_product_id,p.c_product_code,p.c_product_name,p.c_product_version,
        p.c_material_code,p.c_specification,p.c_unit,p.b_enabled,p.j_bom_data,
        r.c_route_id,r.c_route_code,r.c_route_version,r.j_route_data
        from t_mst_product_product p
        left join lateral (select c_route_id,c_route_code,c_route_version,j_route_data
            from t_mst_route_process_route where c_route_status='active'
              and (c_product_id=p.c_product_id or c_product_id=p.c_product_code)
            order by c_route_version desc limit 1) r on true
        order by p.c_product_code''')).mappings().all()
    items=[]
    for row in rows:
        item=dict(row)
        route_data=item.get('j_route_data') or {}
        if isinstance(route_data,str):
            try: route_data=json.loads(route_data)
            except Exception: route_data={}
        processes=db.execute(text('''select c_process_id,c_process_code,c_process_name,n_sequence_no,
            b_required,n_standard_duration,c_duration_unit,j_process_constraints
            from t_mst_route_process where c_route_id=:route order by n_sequence_no'''), {'route':item.get('c_route_id')}).mappings().all() if item.get('c_route_id') else []
        item['routeProcesses']=[dict(p) for p in processes]
        item['routeData']=route_data
        items.append(item)
    return {'items':items}

@router.get('/materials')
def materials(db: Session=Depends(get_db), user=Depends(get_current_user)):
    """Fixed material choices come from synchronized product/inventory masters."""
    rows=db.execute(text('''select material_code, max(material_name) as material_name from (
        select c_material_code as material_code, c_material_code as material_name
        from t_mst_product_product where b_enabled=true and c_material_code is not null and trim(c_material_code)<>''
        union all
        select c_material_code, coalesce(c_material_name,c_material_code)
        from t_mst_material_inventory where c_material_code is not null and trim(c_material_code)<>''
    ) x group by material_code order by material_code''')).mappings().all()
    return {'items':[dict(row) for row in rows]}

@router.get('/resources')
def resources(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select r.c_resource_id,r.c_resource_code,r.c_resource_name,r.c_workshop_code,r.c_resource_type,r.j_capability_data,r.c_resource_status,r.b_enabled,r.d_source_update_time,
        coalesce((select jsonb_agg(jsonb_build_object('bindingId',b.c_binding_id,'processId',p.c_process_id,'processCode',p.c_process_code,'processName',p.c_process_name,'priority',b.n_priority) order by b.n_priority,p.c_process_code)
          from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
          where b.c_resource_id=r.c_resource_id and b.c_status='active' and p.c_status='active'),'[]'::jsonb) as process_bindings
        from t_res_base_resource r order by r.c_resource_code''')).mappings().all()
    items=[]
    for row in rows:
        item=dict(row)
        capability=item.get('j_capability_data') or {}
        if isinstance(capability,str):
            try: capability=json.loads(capability)
            except Exception: capability={}
        code=str(item.get('c_resource_code') or '')
        explicit=capability.get('sourceSystem') or capability.get('source_system')
        if explicit:
            source_system=explicit
        elif code.startswith('SIM-'):
            source_system='SIM模拟数据'
        elif code.startswith('R-REPLAY'):
            source_system='联试/回放数据'
        else:
            source_system='APS本地配置'
        codes=as_list(capability['processCodes']) if 'processCodes' in capability else resolve_process_codes(db,capability.get('process') or [])
        item['workshopBindingStatus']='active' if valid_workshop(item.get('c_workshop_code')) else 'pending'
        item['sourceSystem']=source_system
        item['sourceUpdateTime']=item.get('d_source_update_time')
        items.append(item)
    return {'items':items,'workshops':workshop_options(db)}

@router.get('/process-workshops')
def list_process_workshops(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text("""with catalog as (
      select c_process_code,max(c_process_name) c_process_name from (
        select c_process_code,c_process_name from t_mst_route_process
        union all select c_process_code,c_process_name from t_mst_local_process
        union all select c_process_code,c_process_code from t_mst_process_workshop
      ) p group by c_process_code)
      select p.*,w.c_workshop_code,coalesce(w.c_status,'pending') c_status
      from catalog p left join t_mst_process_workshop w using(c_process_code) order by c_process_code""")).mappings().all()
    return {'items':[dict(row) for row in rows], 'workshops':workshop_options(db)}


@router.put('/process-workshops/{process_code}')
def update_process_workshop(process_code: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    workshop=str(payload.get('workshopCode') or '').strip() or None
    if workshop is not None and not valid_workshop(workshop):
        raise HTTPException(422, detail={'code':'WORKSHOP_INVALID','message':'请选择有效车间'})
    if not db.execute(text("""select 1 from t_mst_local_process where c_process_code=:code
        union all select 1 from t_mst_route_process where c_process_code=:code
        union all select 1 from t_mst_process_workshop where c_process_code=:code limit 1"""), {'code':process_code}).scalar():
        raise HTTPException(404, detail={'code':'PROCESS_NOT_FOUND','message':'工序不存在'})
    before=db.execute(text('select * from t_mst_process_workshop where c_process_code=:code'), {'code':process_code}).mappings().first()
    status='active' if workshop else 'pending'
    db.execute(text("""insert into t_mst_process_workshop(c_process_code,c_workshop_code,c_status,c_source,c_updated_by)
        values(:code,:workshop,:status,'APS_MANUAL',:user) on conflict(c_process_code) do update set
        c_workshop_code=excluded.c_workshop_code,c_status=excluded.c_status,c_source='APS_MANUAL',c_updated_by=excluded.c_updated_by,d_update_time=now()"""),
        {'code':process_code,'workshop':workshop,'status':status,'user':user['sub']})
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values(:log,:user,'PROCESS_WORKSHOP_UPDATE','process_workshop',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""),
        {'log':new_id('audit'),'user':user['sub'],'id':process_code,'before':json.dumps(dict(before),default=str) if before else None,'after':json.dumps(payload,ensure_ascii=False)})
    db.commit()
    return {'processCode':process_code,'workshopCode':workshop,'status':status}


@router.get('/processes')
def processes(db: Session=Depends(get_db), user=Depends(get_current_user)):
    # 设备能力与产品路线必须使用同一套真实工序目录。路线工序来自
    # Node-RED/K3 快照；local_process 只承担设备绑定的稳定引用，不再
    # 作为独立的、可能过期的工序来源。
    rows=db.execute(text('''select coalesce(min(lp.c_process_id),min(p.c_process_id)) as c_process_id,
        p.c_process_code,max(p.c_process_name) as c_process_name,
        max(coalesce(lp.c_process_type,'route')) as c_process_type,
        coalesce(max(lp.c_status) filter (where lp.c_status='active'),'active') as c_status,
        max(lp.c_description) as c_description,
        max(w.c_workshop_code) as c_workshop_code, coalesce(max(w.c_status),'pending') as workshop_binding_status,
        count(distinct b.c_resource_id) filter (where b.c_status='active') as bound_resource_count
        from t_mst_route_process p
        left join t_mst_local_process lp on lp.c_process_code=p.c_process_code
        left join t_mst_process_workshop w on w.c_process_code=p.c_process_code
        left join t_res_process_binding b on b.c_process_id=lp.c_process_id
        group by p.c_process_code
        order by p.c_process_code''')).mappings().all()
    return {'items':[dict(row) for row in rows],'workshops':workshop_options(db)}

@router.post('/processes')
def create_process(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    code=str(payload.get('processCode') or payload.get('code') or '').strip(); name=str(payload.get('processName') or payload.get('name') or '').strip()
    if not code or not name: raise HTTPException(422,detail={'code':'PROCESS_REQUIRED','message':'工序编码和工序名称不能为空'})
    pid=str(payload.get('processId') or new_id('process'))
    try: db.execute(text('''insert into t_mst_local_process(c_process_id,c_process_code,c_process_name,c_process_type,c_description,c_created_by) values(:id,:code,:name,:type,:description,:user)'''), {'id':pid,'code':code,'name':name,'type':payload.get('processType'),'description':payload.get('description'),'user':user['sub']})
    except Exception as exc: db.rollback(); raise HTTPException(409,detail={'code':'PROCESS_DUPLICATE','message':'工序编码已存在'}) from exc
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'PROCESS_CREATE','process',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':pid,'after':json.dumps(payload,ensure_ascii=False)})
    db.commit(); return {'processId':pid,'processCode':code,'status':'created'}

@router.put('/processes/{process_id}')
def update_process(process_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before=db.execute(text('select * from t_mst_local_process where c_process_id=:id or c_process_code=:id limit 1'), {'id':process_id}).mappings().first()
    if not before: raise HTTPException(404,detail={'code':'PROCESS_NOT_FOUND','message':'工序不存在'})
    actual=before['c_process_id']; db.execute(text('''update t_mst_local_process set c_process_code=coalesce(:code,c_process_code),c_process_name=coalesce(:name,c_process_name),c_process_type=coalesce(:type,c_process_type),c_description=coalesce(:description,c_description),d_update_time=now() where c_process_id=:id'''), {'id':actual,'code':payload.get('processCode'),'name':payload.get('processName'),'type':payload.get('processType'),'description':payload.get('description')})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'PROCESS_UPDATE','process',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':actual,'before':json.dumps(dict(before),default=str),'after':json.dumps(payload,ensure_ascii=False)})
    db.commit(); return {'processId':actual,'status':'updated'}

@router.delete('/processes/{process_id}')
def disable_process(process_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    row=db.execute(text('select * from t_mst_local_process where c_process_id=:id or c_process_code=:id limit 1'), {'id':process_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'PROCESS_NOT_FOUND','message':'工序不存在'})
    in_use=db.execute(text("select 1 from t_ord_route_order_process where c_process_id=:id limit 1"), {'id':row['c_process_id']}).scalar()
    if in_use: raise HTTPException(409,detail={'code':'PROCESS_IN_USE','message':'已有订单工艺引用该工序，不能删除，请先停用设备绑定并处理订单工艺'})
    db.execute(text("update t_mst_local_process set c_status='disabled',d_update_time=now() where c_process_id=:id"), {'id':row['c_process_id']})
    db.execute(text("update t_res_process_binding set c_status='disabled',d_update_time=now() where c_process_id=:id"), {'id':row['c_process_id']})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,c_result_status) values(:log,:user,'PROCESS_DISABLE','process',:id,cast(:before as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':row['c_process_id'],'before':json.dumps(dict(row),default=str)})
    db.commit(); return {'processId':row['c_process_id'],'status':'disabled'}

@router.get('/resources/{resource_id}/process-bindings')
def resource_process_bindings(resource_id: str, db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select b.c_binding_id,p.c_process_id,p.c_process_code,p.c_process_name,b.n_priority,b.c_status from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id where (b.c_resource_id=:id or b.c_resource_id=(select c_resource_id from t_res_base_resource where c_resource_code=:id limit 1)) and b.c_status='active' order by b.n_priority,p.c_process_code'''), {'id':resource_id}).mappings().all(); return {'items':[dict(x) for x in rows]}

@router.post('/resources/{resource_id}/process-bindings')
def create_resource_process_binding(resource_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    resource=db.execute(text('select c_resource_id from t_res_base_resource where c_resource_id=:id or c_resource_code=:id limit 1'), {'id':resource_id}).scalar()
    process=db.execute(text('select c_process_id from t_mst_local_process where (c_process_id=:value or c_process_code=:value) and c_status=\'active\''), {'value':str(payload.get('processId') or payload.get('processCode') or '').strip()}).scalar()
    if not resource or not process: raise HTTPException(422,detail={'code':'PROCESS_BINDING_REFERENCE_INVALID','message':'设备或本地工序不存在'})
    resource_row=db.execute(text('select c_workshop_code from t_res_base_resource where c_resource_id=:id'), {'id':resource}).mappings().one()
    code=db.execute(text('select c_process_code from t_mst_local_process where c_process_id=:id'), {'id':process}).scalar_one()
    validate_scope(db, resource_row['c_workshop_code'], [code])
    bid=str(payload.get('bindingId') or new_id('resource-process'))
    try: db.execute(text('''insert into t_res_process_binding(c_binding_id,c_resource_id,c_process_id,n_priority,c_created_by) values(:id,:resource,:process,:priority,:user) on conflict(c_resource_id,c_process_id) do update set c_status='active',n_priority=excluded.n_priority,d_update_time=now()'''), {'id':bid,'resource':resource,'process':process,'priority':int(payload.get('priority') or 0),'user':user['sub']})
    except Exception as exc: db.rollback(); raise HTTPException(409,detail={'code':'PROCESS_BINDING_DUPLICATE','message':'设备已绑定此工序'}) from exc
    db.execute(text("""update t_res_base_resource r set j_capability_data=coalesce(j_capability_data,'{}'::jsonb) || jsonb_build_object('processCodes',
        (select coalesce(jsonb_agg(p.c_process_code),'[]'::jsonb) from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
        where b.c_resource_id=r.c_resource_id and b.c_status='active')),d_update_time=now() where r.c_resource_id=:id"""), {'id':resource})
    db.commit(); return {'bindingId':bid,'status':'created'}

@router.delete('/resources/process-bindings/{binding_id}')
def delete_resource_process_binding(binding_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    resource=db.execute(text('select c_resource_id from t_res_process_binding where c_binding_id=:id'), {'id':binding_id}).scalar()
    result=db.execute(text("update t_res_process_binding set c_status='disabled',d_update_time=now() where c_binding_id=:id and c_status='active'"), {'id':binding_id})
    if result.rowcount != 1: raise HTTPException(404,detail={'code':'PROCESS_BINDING_NOT_FOUND','message':'设备工序绑定不存在'})
    db.execute(text("""update t_res_base_resource r set j_capability_data=coalesce(j_capability_data,'{}'::jsonb) || jsonb_build_object('processCodes',
        (select coalesce(jsonb_agg(p.c_process_code),'[]'::jsonb) from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
        where b.c_resource_id=r.c_resource_id and b.c_status='active')),d_update_time=now() where r.c_resource_id=:id"""), {'id':resource})
    db.commit(); return {'bindingId':binding_id,'status':'deleted'}


def _debug_datetime(value):
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        except ValueError as exc:
            raise HTTPException(422, detail={'code': 'DEBUG_TIME_EFFECTIVE_TIME_INVALID', 'message': '生效时间必须是有效的 ISO 日期时间'}) from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _debug_refs(db: Session, payload: dict, *, current=None):
    """Resolve implementation master-data references to stable IDs/codes."""
    product_value = str(payload.get('productId') or payload.get('productCode') or (current or {}).get('c_product_id') or '').strip()
    process_value = str(payload.get('processCode') or payload.get('processId') or (current or {}).get('c_process_code') or '').strip()
    resource_value = str(payload.get('resourceCode') or payload.get('resourceId') or (current or {}).get('c_resource_code') or '').strip()
    if not product_value or not process_value or not resource_value:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_REFERENCE_REQUIRED', 'message': '产品、工序和设备均为必填项'})
    product = db.execute(text('''select c_product_id,c_product_code,c_product_name
        from t_mst_product_product where b_enabled=true and (c_product_id=:value or c_product_code=:value) limit 1'''), {'value': product_value}).mappings().first()
    if not product:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_PRODUCT_NOT_FOUND', 'message': f'产品不存在：{product_value}'})
    process = db.execute(text('''select p.c_process_id,p.c_process_code,p.c_process_name,r.c_product_id
        from t_mst_route_process p join t_mst_route_process_route r on r.c_route_id=p.c_route_id
        where (p.c_process_id=:value or p.c_process_code=:value) and r.c_route_status='active'
        order by r.c_route_version desc limit 1'''), {'value': process_value}).mappings().first()
    if not process:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_PROCESS_NOT_FOUND', 'message': f'工序不存在：{process_value}'})
    resource = db.execute(text('''select c_resource_id,c_resource_code,c_resource_name
        from t_res_base_resource where b_enabled=true and (c_resource_id=:value or c_resource_code=:value) limit 1'''), {'value': resource_value}).mappings().first()
    if not resource:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_RESOURCE_NOT_FOUND', 'message': f'设备不存在：{resource_value}'})
    return product, process, resource


def _debug_item(row):
    item = dict(row)
    item['debugMinutes'] = float(item.pop('n_debug_minutes') or 0)
    item['effectiveTime'] = item.pop('d_effective_time')
    item['status'] = item.pop('c_status')
    item['productId'] = item.pop('c_product_id')
    item['processCode'] = item.pop('c_process_code')
    item['processId'] = item.pop('c_process_id')
    item['resourceCode'] = item.pop('c_resource_code')
    item['debugTimeId'] = item.pop('c_debug_time_id')
    item['note'] = item.pop('c_note')
    item['source'] = item.pop('c_source')
    item['createdBy'] = item.pop('c_created_by')
    return item


@router.get('/debug-times')
def list_debug_times(
    product: str = Query('', alias='product'),
    process: str = Query('', alias='process'),
    resource: str = Query('', alias='resource'),
    status: str = Query('', alias='status'),
    db: Session = Depends(get_db), user=Depends(get_current_user),
):
    clauses = ['1=1']
    params = {}
    for key, value, fields in (
        ('product', product, ('d.c_product_id', 'p.c_product_code', 'p.c_product_name')),
        ('process', process, ('d.c_process_code', 'pr.c_process_name')),
        ('resource', resource, ('d.c_resource_code', 'r.c_resource_name')),
    ):
        if value.strip():
            params[key] = f'%{value.strip()}%'
            clauses.append('(' + ' or '.join(f'{field} ilike :{key}' for field in fields) + ')')
    if status.strip():
        clauses.append('d.c_status=:status'); params['status'] = status.strip()
    rows = db.execute(text(f'''select d.c_debug_time_id,d.c_product_id,d.c_process_code,d.c_process_id,
        d.c_resource_code,d.n_debug_minutes,d.c_status,d.d_effective_time,d.c_note,d.c_source,d.c_created_by,
        p.c_product_code,p.c_product_name,pr.c_process_name,r.c_resource_name
        from t_mst_device_debug_time d
        left join t_mst_product_product p on p.c_product_id=d.c_product_id
        left join lateral (select c_process_name from t_mst_route_process where c_process_code=d.c_process_code order by c_process_id limit 1) pr on true
        left join t_res_base_resource r on r.c_resource_code=d.c_resource_code
        where {' and '.join(clauses)}
        order by p.c_product_code,d.c_process_code,d.c_resource_code'''), params).mappings().all()
    return {'items': [_debug_item(row) for row in rows]}


@router.post('/debug-times')
def create_debug_time(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    product, process, resource = _debug_refs(db, payload)
    try:
        minutes = float(payload.get('debugMinutes'))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_MINUTES_INVALID', 'message': '调试时间必须是非负数字'}) from exc
    if minutes < 0:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_MINUTES_INVALID', 'message': '调试时间不能小于0分钟'})
    status = str(payload.get('status') or 'enabled').strip()
    if status not in {'enabled', 'disabled'}:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_STATUS_INVALID', 'message': '状态只能为启用或停用'})
    debug_id = str(payload.get('debugTimeId') or new_id('debug-time'))
    try:
        db.execute(text('''insert into t_mst_device_debug_time
            (c_debug_time_id,c_product_id,c_process_code,c_process_id,c_resource_code,n_debug_minutes,c_status,d_effective_time,c_note,c_source,c_created_by)
            values (:id,:product,:process_code,:process_id,:resource,:minutes,:status,:effective,:note,'APS_MANUAL',:user)'''), {
            'id': debug_id, 'product': product['c_product_id'], 'process_code': process['c_process_code'], 'process_id': process['c_process_id'],
            'resource': resource['c_resource_code'], 'minutes': minutes, 'status': status,
            'effective': _debug_datetime(payload.get('effectiveTime')), 'note': str(payload.get('note') or '').strip() or None, 'user': user['sub'],
        })
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, detail={'code': 'DEBUG_TIME_DUPLICATE', 'message': '同一产品、工序、设备的调试时间已存在'}) from exc
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values(:log,:user,'DEVICE_DEBUG_TIME_CREATE','device_debug_time',:id,cast(:after as jsonb),'success')"""), {'log': new_id('audit'), 'user': user['sub'], 'id': debug_id, 'after': json.dumps(payload, ensure_ascii=False, default=str)})
    db.commit()
    return {'debugTimeId': debug_id, 'status': 'created'}


@router.put('/debug-times/{debug_time_id}')
def update_debug_time(debug_time_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before = db.execute(text('select * from t_mst_device_debug_time where c_debug_time_id=:id'), {'id': debug_time_id}).mappings().first()
    if not before:
        raise HTTPException(404, detail={'code': 'DEBUG_TIME_NOT_FOUND', 'message': '调试时间记录不存在'})
    merged = {**dict(before), **payload}
    product, process, resource = _debug_refs(db, merged, current=before)
    try:
        minutes = float(merged.get('debugMinutes', before['n_debug_minutes']))
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_MINUTES_INVALID', 'message': '调试时间必须是非负数字'}) from exc
    if minutes < 0:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_MINUTES_INVALID', 'message': '调试时间不能小于0分钟'})
    status = str(merged.get('status') or before['c_status']).strip()
    if status not in {'enabled', 'disabled'}:
        raise HTTPException(422, detail={'code': 'DEBUG_TIME_STATUS_INVALID', 'message': '状态只能为启用或停用'})
    try:
        db.execute(text('''update t_mst_device_debug_time set c_product_id=:product,c_process_code=:process_code,c_process_id=:process_id,
            c_resource_code=:resource,n_debug_minutes=:minutes,c_status=:status,d_effective_time=:effective,c_note=:note,d_update_time=now()
            where c_debug_time_id=:id'''), {'id': debug_time_id, 'product': product['c_product_id'], 'process_code': process['c_process_code'], 'process_id': process['c_process_id'], 'resource': resource['c_resource_code'], 'minutes': minutes, 'status': status, 'effective': _debug_datetime(merged.get('effectiveTime', before['d_effective_time'])), 'note': str(merged.get('note') or '').strip() or None})
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, detail={'code': 'DEBUG_TIME_DUPLICATE', 'message': '同一产品、工序、设备的调试时间已存在'}) from exc
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values(:log,:user,'DEVICE_DEBUG_TIME_UPDATE','device_debug_time',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""), {'log': new_id('audit'), 'user': user['sub'], 'id': debug_time_id, 'before': json.dumps(dict(before), default=str), 'after': json.dumps(payload, ensure_ascii=False, default=str)})
    db.commit()
    return {'debugTimeId': debug_time_id, 'status': 'updated'}


@router.delete('/debug-times/{debug_time_id}')
def disable_debug_time(debug_time_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before = db.execute(text('select * from t_mst_device_debug_time where c_debug_time_id=:id'), {'id': debug_time_id}).mappings().first()
    if not before:
        raise HTTPException(404, detail={'code': 'DEBUG_TIME_NOT_FOUND', 'message': '调试时间记录不存在'})
    db.execute(text("update t_mst_device_debug_time set c_status='disabled',d_update_time=now() where c_debug_time_id=:id"), {'id': debug_time_id})
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,c_result_status)
        values(:log,:user,'DEVICE_DEBUG_TIME_DISABLE','device_debug_time',:id,cast(:before as jsonb),'success')"""), {'log': new_id('audit'), 'user': user['sub'], 'id': debug_time_id, 'before': json.dumps(dict(before), default=str)})
    db.commit()
    return {'debugTimeId': debug_time_id, 'status': 'disabled'}

def _replace_resource_bindings(db, resource_id, capability, user_id):
    """Save scope/capability/bindings atomically; never delete and rebind in the browser."""
    db.execute(text("update t_res_process_binding set c_status='disabled',d_update_time=now() where c_resource_id=:id"), {'id':resource_id})
    priorities=capability.get('processPriorities') or {}
    for code in capability.get('processCodes') or []:
        process=db.execute(text('select c_process_id,c_process_name from t_mst_local_process where c_process_code=:code'), {'code':code}).mappings().first()
        if not process:
            continue
        db.execute(text("""insert into t_res_process_binding(c_binding_id,c_resource_id,c_process_id,n_priority,c_created_by)
            values(:id,:resource,:process,:priority,:user) on conflict(c_resource_id,c_process_id) do update set
            c_status='active',n_priority=excluded.n_priority,d_update_time=now()"""),
            {'id':new_id('resource-process'),'resource':resource_id,'process':process['c_process_id'],
             'priority':int(priorities.get(code) or priorities.get(process['c_process_name']) or 0),'user':user_id})


@router.post('/resources')
def create_resource(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    resource_id=str(payload.get('resourceId') or payload.get('resourceCode') or new_id('resource'))
    code=str(payload.get('resourceCode') or resource_id).strip()
    name=str(payload.get('resourceName') or code).strip()
    if not code or not name:
        raise HTTPException(422, detail={'code':'RESOURCE_REQUIRED','message':'设备编码和名称不能为空'})
    capability=normalize_resource_capability(db, payload.get('capability'))
    validate_scope(db, payload.get('workshopCode'), capability['processCodes'])
    db.execute(text('''insert into t_res_base_resource
        (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_type,j_capability_data,c_resource_status,b_enabled)
        values(:id,:code,:name,:workshop,:type,cast(:capability as jsonb),:status,:enabled)'''),
        {'id':resource_id,'code':code,'name':name,'workshop':payload.get('workshopCode'),'type':payload.get('resourceType','equipment'),
         'capability':json.dumps(capability,ensure_ascii=False,default=str),'status':payload.get('status','available'),'enabled':payload.get('enabled',True)})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'RESOURCE_CREATE','resource',:id,cast(:after as jsonb),'success')"),
               {'log':new_id('audit'),'user':user['sub'],'id':resource_id,'after':json.dumps(payload,ensure_ascii=False,default=str)})
    _replace_resource_bindings(db, resource_id, capability, user['sub'])
    db.commit(); return {'resourceId':resource_id,'resourceCode':code,'status':'created'}

@router.put('/resources/{resource_id}')
def update_resource(resource_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before=db.execute(text('select * from t_res_base_resource where c_resource_id=:id or c_resource_code=:id limit 1'),{'id':resource_id}).mappings().first()
    if not before:
        raise HTTPException(404, detail={'code':'RESOURCE_NOT_FOUND','message':'设备不存在'})
    capability=normalize_resource_capability(db, {**dict(before['j_capability_data'] or {}), **(payload.get('capability') or {})})
    # A supplied process list replaces the old list even if legacy keys differ.
    if isinstance(payload.get('capability'),dict) and any(k in payload['capability'] for k in ('processCodes','processCode','processes','process_code','process')):
        capability.update(normalize_resource_capability(db, payload['capability']))
    validate_scope(db, payload.get('workshopCode', before['c_workshop_code']), capability['processCodes'])
    result=db.execute(text('''update t_res_base_resource set
        c_resource_name=coalesce(:name,c_resource_name),
        c_workshop_code=coalesce(:workshop,c_workshop_code),
        c_resource_status=coalesce(:status,c_resource_status),
        j_capability_data=coalesce(cast(:capability as jsonb),j_capability_data),
        d_update_time=now()
        where c_resource_id=:id or c_resource_code=:id'''),
        {'id':resource_id,'name':payload.get('resourceName'),'workshop':payload.get('workshopCode'),'status':payload.get('status'),
         'capability':json.dumps(capability,ensure_ascii=False,default=str) if capability is not None else None})
    if result.rowcount != 1:
        raise HTTPException(404, detail={'code':'RESOURCE_NOT_FOUND','message':'设备不存在'})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'RESOURCE_UPDATE','resource',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"),
               {'log':new_id('audit'),'user':user['sub'],'id':resource_id,'before':json.dumps(dict(before),default=str),'after':json.dumps(payload,ensure_ascii=False,default=str)})
    _replace_resource_bindings(db, before['c_resource_id'], capability, user['sub'])
    db.commit(); return {'resourceId':before['c_resource_id'],'status':'updated'}

@router.get('/resource-areas')
def resource_areas(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select c_work_area_id,c_work_area_code,c_work_area_name,c_workshop_code,c_area_status,b_enabled
        from t_res_work_area where b_enabled=true order by c_work_area_code''')).mappings().all()
    return {'items':[dict(row) for row in rows]}

@router.post('/resource-areas/sync')
def sync_resource_areas(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    items=payload.get('items') or []
    updates=payload.get('resourceUpdates') or []
    seen=set()
    for item in items:
        code=str(item.get('code') or '').strip(); name=str(item.get('name') or '').strip()
        if not code or not name: raise HTTPException(422, detail={'code':'RESOURCE_AREA_REQUIRED','message':'区域编码和名称不能为空'})
        if code in seen: raise HTTPException(422, detail={'code':'RESOURCE_AREA_DUPLICATE','message':'区域编码不能重复'})
        seen.add(code)
        area_id=str(item.get('id') or code)
        db.execute(text('''insert into t_res_work_area(c_work_area_id,c_work_area_code,c_work_area_name,c_workshop_code,c_area_status,b_enabled)
            values(:id,:code,:name,:workshop,:status,true)
            on conflict(c_work_area_id) do update set c_work_area_code=excluded.c_work_area_code,c_work_area_name=excluded.c_work_area_name,c_workshop_code=excluded.c_workshop_code,c_area_status=excluded.c_area_status,b_enabled=true,d_update_time=now()'''),
            {'id':area_id,'code':code,'name':name,'workshop':item.get('workshopCode'),'status':item.get('status','启用')})
    for update in updates:
        resource=str(update.get('resourceCode') or update.get('resourceId') or '').strip()
        if not resource: continue
        row=db.execute(text('select c_resource_id,j_capability_data from t_res_base_resource where c_resource_id=:id or c_resource_code=:id limit 1'),{'id':resource}).mappings().first()
        if not row: raise HTTPException(422, detail={'code':'RESOURCE_NOT_FOUND','message':f'设备不存在：{resource}'})
        capability=dict(row['j_capability_data'] or {})
        capability['workArea']=str(update.get('workArea') or '')
        db.execute(text('update t_res_base_resource set j_capability_data=cast(:capability as jsonb),d_update_time=now() where c_resource_id=:id'),{'id':row['c_resource_id'],'capability':json.dumps(capability,ensure_ascii=False,default=str)})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'RESOURCE_AREA_SYNC','resource_area',:id,cast(:after as jsonb),'success')"),
               {'log':new_id('audit'),'user':user['sub'],'id':new_id('area-sync'),'after':json.dumps({'items':items,'resourceUpdates':updates},ensure_ascii=False,default=str)})
    db.commit(); return {'createdOrUpdated':len(items),'resourceUpdated':len(updates),'status':'saved'}

@router.get('/routes')
def routes(db: Session=Depends(get_db), user=Depends(get_current_user), pool_only: bool=False):
    if not pool_only:
        rows=db.execute(text('select c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data from t_mst_route_process_route order by c_route_code,c_route_version')).mappings().all()
        return {'items':[dict(x) for x in rows]}
    return _pool_routes(db)


def _pool_routes(db: Session) -> dict:
    """Read the whole plan pool, preserving each order's explicit route choice.

    This projection is read-only: it never recalculates readiness or imports
    routes. Its order/material labels use the same rules as the pool list.
    """
    rows=db.execute(text('''with pool as (
        select o.*,
            count(*) over (partition by coalesce(o.c_order_no,o.c_order_id)) as line_count,
            row_number() over (partition by coalesce(o.c_order_no,o.c_order_id) order by o.c_order_id) as line_index
        from t_ord_base_production_order o where o.c_order_status <> 'source_excluded'
    )
    select o.c_order_id,o.c_order_no,o.c_order_line_no,o.line_count,o.line_index,
        o.c_product_id,coalesce(p.c_product_name,o.c_product_id) as c_product_name,
        coalesce(o.c_specification,p.c_specification) as c_specification,o.c_order_status,
        r.c_route_id,r.c_route_code,r.c_route_version,r.c_product_id as route_product_id,
        r.c_route_status,r.j_route_data
    from pool o
    left join t_mst_product_product p on p.c_product_id=o.c_product_id or p.c_product_code=o.c_product_id
    left join lateral (
        select r.* from t_mst_route_process_route r
        where (r.c_product_id is null or r.c_product_id in (o.c_product_id,p.c_product_id,p.c_product_code))
          and case
            when nullif(o.c_route_id,'') is not null then r.c_route_id=o.c_route_id
            when nullif(o.c_route_code,'') is not null then r.c_route_code=o.c_route_code
            else r.c_route_status='active' and r.c_product_id in (o.c_product_id,p.c_product_id,p.c_product_code)
          end
        order by r.c_route_version desc,r.c_route_id limit 1
    ) r on true
    order by r.c_route_code,r.c_route_version,o.c_order_no,o.c_order_id''')).mappings().all()
    items={}
    orders=[]
    for row in rows:
        order={key:row[key] for key in (
            'c_order_id','c_order_no','c_product_id','c_product_name',
            'c_specification','c_order_status','c_route_id','c_route_code')}
        name=str(row['c_product_name'] or '').strip()
        order['c_product_display_name']=name if name != str(row['c_product_id'] or '').strip() else None
        base=str(row['c_order_no'] or row['c_order_id'] or '')
        line=str(row['c_order_line_no'] or row['line_index']).zfill(2)
        order['c_order_display_no']=f'{base}-{line}' if row['line_count'] > 1 else base
        orders.append(order)
        if row['c_route_id'] is not None:
            items.setdefault(row['c_route_id'],{
                **{key:row[key] for key in ('c_route_id','c_route_code','c_route_version','c_route_status','j_route_data')},
                'c_product_id':row['route_product_id'],
            })
    return {'items':list(items.values()),'orders':orders,'scope':'plan_pool',
            'unmatchedOrderCount':sum(not order['c_route_id'] for order in orders)}

def _route_process_payload(route_id: str, route_data: dict) -> list[dict]:
    """Normalize UI/K3 route data into the process-master shape used by APS.

    The route JSON is kept as the traceable source snapshot, while the
    normalized rows are what the scheduler reads.  Manual implementation data
    may arrive as ``processes`` or as a structure plus variant takt settings.
    """
    route_data = route_data if isinstance(route_data, dict) else {}
    # 工艺建模页面允许按工序逐步补充节拍。编辑已存在的路线时，尚未
    # 配置的工序保留 0 并继续显示“待补充”，不应阻止当前工序保存；
    # 排程引擎仍会在正式排产前拒绝缺少标准工时的路线。
    allow_incomplete = bool(route_data.get('allowIncomplete'))
    raw = route_data.get('processes') or []
    if not raw:
        raw = [{'processName': step, 'processCode': f'OP-{index + 1:03d}', 'sequenceNo': index + 1}
               for index, step in enumerate(route_data.get('structure') or [])]
    variants = route_data.get('variants') or []
    duration_by_name: dict[str, float] = {}
    constraints_by_name: dict[str, dict] = {}
    for variant in variants:
        config = (variant or {}).get('config') or {}
        takt = config.get('takt') or {}
        for name, value in takt.items():
            if name in duration_by_name:
                continue
            if isinstance(value, dict):
                explicit = value.get('standardDuration') or value.get('durationMinutes')
                if explicit is not None:
                    try:
                        explicit_minutes = float(explicit)
                    except (TypeError, ValueError):
                        explicit_minutes = 0
                    if explicit_minutes > 0:
                        duration_by_name[name] = explicit_minutes
                        continue
                rate = str(value.get('rate') or '').strip()
                import re
                match = re.match(r'^([0-9]+(?:\.[0-9]+)?)\s*(?:件/小时|件\/小时|/小时|小时)?', rate)
                if match and float(match.group(1)) > 0:
                    duration_by_name[name] = 60.0 / float(match.group(1))
                    constraints_by_name[name] = {'ratePerHour': float(match.group(1)), 'durationSource': 'APS_TAKT_RATE'}
    normalized: list[dict] = []
    seen_codes: set[str] = set()
    for index, item in enumerate(raw):
        item = item if isinstance(item, dict) else {'processName': str(item)}
        name = str(item.get('processName') or item.get('name') or item.get('processCode') or '').strip()
        code = str(item.get('processCode') or item.get('code') or f'OP-{index + 1:03d}').strip()
        if not name or not code:
            raise HTTPException(422, detail={'code': 'ROUTE_PROCESS_REQUIRED', 'message': '工序编码和工序名称不能为空'})
        if code in seen_codes:
            raise HTTPException(422, detail={'code': 'ROUTE_PROCESS_DUPLICATE', 'message': f'工序编码重复：{code}'})
        seen_codes.add(code)
        raw_duration = item.get('standardDuration')
        if raw_duration is None:
            raw_duration = item.get('durationMinutes')
        duration_unit = item.get('durationUnit') or CANONICAL_DURATION_UNIT
        duration = raw_duration
        if duration is None:
            duration = duration_by_name.get(name)
        else:
            try:
                explicit_value = float(duration)
            except (TypeError, ValueError):
                explicit_value = 0
            # A synchronized K3 route can intentionally carry zero while the
            # implementation variant already contains a maintained takt.
            # In that case use the explicit variant conversion; a zero with
            # no variant remains a hard validation error.
            if explicit_value <= 0 and name in duration_by_name:
                duration = duration_by_name[name]
        if duration is None:
            if allow_incomplete:
                duration = 0
            else:
                raise HTTPException(422, detail={'code': 'ROUTE_DURATION_REQUIRED', 'message': f'工序 {name} 必须填写大于 0 的标准工时（分钟/工单）或标准节拍（件/小时）'})
        try:
            # The database contract is always minute/order.  A rate supplied
            # by the prototype is converted here rather than being mistaken
            # for a minute value by the scheduler.
            duration_minutes = duration_to_minutes(duration, duration_unit)
        except ValueError as exc:
            raise HTTPException(422, detail={'code': 'ROUTE_DURATION_UNIT_INVALID', 'message': str(exc)}) from exc
        if duration_minutes <= 0 and not allow_incomplete:
            raise HTTPException(422, detail={'code': 'ROUTE_DURATION_REQUIRED', 'message': f'工序 {name} 必须填写大于 0 的标准工时（分钟/工单）或标准节拍（件/小时）'})
        constraints = item.get('constraints') if isinstance(item.get('constraints'), dict) else {}
        constraints = {**constraints_by_name.get(name, {}), **constraints}
        if duration_minutes <= 0 and allow_incomplete:
            constraints = {**constraints, 'durationQuality': 'MISSING', 'durationSource': constraints.get('durationSource') or 'APS_IMPLEMENTATION_PENDING'}
        if str(duration_unit).strip().lower() not in {'minute', 'minutes', 'min', 'm', '分钟', '分', 'minute/order', '分钟/工单'}:
            constraints = {**constraints, 'durationSourceUnit': str(duration_unit)}
        normalized.append({
            'processId': str(item.get('processId') or f'{route_id}-{code}'),
            'processCode': code,
            'processName': name,
            'sequenceNo': int(item.get('sequenceNo') or index + 1),
            'required': bool(item.get('required', True)),
            'standardDuration': float(duration_minutes),
            'durationUnit': CANONICAL_DURATION_UNIT,
            'constraints': constraints,
        })
    normalized.sort(key=lambda item: (item['sequenceNo'], item['processCode']))
    for index, item in enumerate(normalized, 1):
        item['sequenceNo'] = index
    return normalized

def _sync_manual_route_processes(db: Session, route_id: str, route_data: dict) -> int:
    processes = _route_process_payload(route_id, route_data)
    incoming = {item['processId'] for item in processes}
    existing = db.execute(text('select c_process_id from t_mst_route_process where c_route_id=:route'), {'route': route_id}).scalars().all()
    stale = set(existing) - incoming
    if stale:
        referenced = db.execute(text('select c_process_id from t_ord_route_order_process where c_process_id = any(:ids) limit 1'), {'ids': list(stale)}).scalar()
        if referenced:
            raise HTTPException(409, detail={'code': 'ROUTE_PROCESS_IN_USE', 'message': '已有订单引用被删除的工序，不能直接删除，请先处理订单工艺'})
        db.execute(text('delete from t_mst_route_process where c_route_id=:route and c_process_id = any(:ids)'), {'route': route_id, 'ids': list(stale)})
    for item in processes:
        db.execute(text('''insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,
             n_standard_duration,c_duration_unit,j_process_constraints,d_source_update_time)
            values(:id,:route,:code,:name,:seq,:required,:duration,:unit,cast(:constraints as jsonb),null)
            on conflict(c_process_id) do update set
              c_route_id=excluded.c_route_id,c_process_code=excluded.c_process_code,
              c_process_name=excluded.c_process_name,n_sequence_no=excluded.n_sequence_no,
              b_required=excluded.b_required,n_standard_duration=excluded.n_standard_duration,
              c_duration_unit=excluded.c_duration_unit,j_process_constraints=excluded.j_process_constraints,
              d_source_update_time=null,d_update_time=now()'''), {
            'id': item['processId'], 'route': route_id, 'code': item['processCode'],
            'name': item['processName'], 'seq': item['sequenceNo'], 'required': item['required'],
            'duration': item['standardDuration'], 'unit': item['durationUnit'],
            'constraints': json.dumps(item['constraints'], ensure_ascii=False, default=str),
        })
    return len(processes)

@router.post('/routes')
def create_route(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    route_id=str(payload.get('routeId') or new_id('route')); code=str(payload.get('routeCode') or route_id)
    route_data = payload.get('routeData') if isinstance(payload.get('routeData'), dict) else {}
    process_count = _sync_manual_route_processes(db, route_id, route_data) if (route_data.get('processes') or route_data.get('structure')) else 0
    db.execute(text('''insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data) values(:id,:code,:version,:product,:status,cast(:data as jsonb))'''), {'id':route_id,'code':code,'version':payload.get('version','V1.0'),'product':payload.get('productId'),'status':payload.get('status','active'),'data':json.dumps({**route_data,'processes':_route_process_payload(route_id, route_data) if process_count else []},ensure_ascii=False,default=str)})
    db.commit(); return {'routeId':route_id,'routeCode':code,'status':'saved'}

@router.put('/routes/{route_id}')
def update_route(route_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    route = db.execute(text('select c_route_id from t_mst_route_process_route where c_route_id=:id or c_route_code=:id limit 1'), {'id': route_id}).scalar()
    if not route:
        raise HTTPException(404, detail={'code':'ROUTE_NOT_FOUND','message':'工艺路线不存在'})
    actual_route_id = str(route)
    route_data = payload.get('routeData') if isinstance(payload.get('routeData'), dict) else {}
    process_count = _sync_manual_route_processes(db, actual_route_id, route_data) if (route_data.get('processes') is not None or route_data.get('structure') is not None) else None
    if process_count is not None:
        route_data = {**route_data, 'processes': _route_process_payload(actual_route_id, route_data)}
    result=db.execute(text('''update t_mst_route_process_route set c_route_code=coalesce(:code,c_route_code),c_product_id=coalesce(:product,c_product_id),c_route_status=coalesce(:status,c_route_status),j_route_data=cast(:data as jsonb),d_update_time=now() where c_route_id=:id'''), {'id':actual_route_id,'code':payload.get('routeCode'),'product':payload.get('productId'),'status':payload.get('status'),'data':json.dumps(route_data,ensure_ascii=False,default=str)})
    if result.rowcount != 1: raise HTTPException(404,detail={'code':'ROUTE_NOT_FOUND','message':'工艺路线不存在'})
    db.commit(); return {'routeId':actual_route_id,'processes':process_count,'status':'saved'}

@router.get('/rules')
def rules(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('select c_rule_version_id,c_rule_version_no,c_rule_status,j_rule_snapshot,c_created_by,d_published_time,d_create_time from t_cfg_rule_schedule_rule_version order by d_create_time desc')).mappings().all(); return {'items':[dict(x) for x in rows]}

@router.post('/rules/{rule_id}/publish')
def publish_rule(rule_id: str, db: Session=Depends(get_db), user=Depends(require_permission('RULE_PUBLISH'))):
    row=db.execute(text('select * from t_cfg_rule_schedule_rule_version where c_rule_version_id=:id for update'),{'id':rule_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'RULE_NOT_FOUND','message':'规则版本不存在'})
    snapshot=row.get('j_rule_snapshot') or {}
    if not isinstance(snapshot, dict) or not snapshot:
        raise HTTPException(422, detail={'code':'RULE_SNAPSHOT_REQUIRED','message':'规则发布必须包含完整参数快照'})
    if not isinstance(snapshot.get('gradeOrder'), list) or not snapshot.get('gradeOrder'):
        raise HTTPException(422, detail={'code':'RULE_GRADE_ORDER_REQUIRED','message':'规则必须配置客户等级优先级'})
    if 'dueToleranceDays' in snapshot and (not isinstance(snapshot['dueToleranceDays'], (int,float)) or snapshot['dueToleranceDays'] < 0):
        raise HTTPException(422, detail={'code':'RULE_DUE_TOLERANCE_INVALID','message':'交期容差必须为非负数'})
    db.execute(text("update t_cfg_rule_schedule_rule_version set c_rule_status='archived' where c_rule_status='published' and c_rule_version_id<>:id"),{'id':rule_id})
    db.execute(text("update t_cfg_rule_schedule_rule_version set c_rule_status='published',d_published_time=now(),d_update_time=now() where c_rule_version_id=:id"),{'id':rule_id})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'RULE_PUBLISH','rule',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':rule_id,'before':json.dumps({'status':row['c_rule_status'],'snapshot':row['j_rule_snapshot']},default=str),'after':json.dumps({'status':'published','snapshot':snapshot},default=str)})
    db.commit(); return {'ruleVersionId':rule_id,'status':'published','snapshot':snapshot}

@router.get('/audit')
def audit(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('select c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status,c_failure_reason,d_create_time from t_aud_log_operation_log order by d_create_time desc limit 200')).mappings().all(); return {'items':[dict(x) for x in rows]}

@router.get('/permissions/summary')
def permission_summary(db: Session=Depends(get_db), user=Depends(get_current_user)):
    """Return live ACL counters used by the settings permission view.

    The page must not display hard-coded permission metrics: roles/users and the
    latest permission audit entry are all read from the same ACL/audit tables as
    the authorization middleware.
    """
    role_count = db.execute(text("select count(*) from t_sys_base_role where b_enabled=true")).scalar() or 0
    user_count = db.execute(text("select count(*) from t_sys_base_user where b_enabled=true and c_user_status='active'")).scalar() or 0
    high_risk = db.execute(text("""
        select count(distinct c_permission_code)
        from t_sys_acl_role_permission
        where c_permission_action='write'
          and c_permission_code in ('RULE_PUBLISH','SCHEDULE_ADOPT','TASK_ADJUST','ORDER_LOCK','MES_PUSH','RISK_CLOSE','MASTER_DATA_WRITE')
    """)).scalar() or 0
    last_change = db.execute(text("""
        select d_create_time
        from t_aud_log_operation_log
        where c_business_type in ('permission','role','user')
           or c_action_code ilike '%PERMISSION%'
        order by d_create_time desc
        limit 1
    """)).scalar()
    return {
        'roleCount': int(role_count),
        'userCount': int(user_count),
        'highRiskPermissionCount': int(high_risk),
        'lastPermissionChange': last_change.isoformat() if last_change else None,
    }

@router.post('/rules/compare')
def compare_rules(payload: dict, db: Session=Depends(get_db), user=Depends(get_current_user)):
    ids=payload.get('versionIds') or payload.get('version_ids') or []
    if len(ids)<2: raise HTTPException(422,detail={'code':'COMPARE_REQUIRES_TWO','message':'至少选择两个规则版本'})
    rows=db.execute(text("select c_rule_version_id,c_rule_version_no,c_rule_status,j_rule_snapshot,d_published_time from t_cfg_rule_schedule_rule_version where c_rule_version_id = any(:ids)"),{'ids':ids}).mappings().all()
    items=[dict(row) for row in rows]
    snapshots=[(row.get('j_rule_snapshot') or {}) for row in items]
    keys=sorted({key for snapshot in snapshots for key in snapshot.keys()})
    changed=[]
    for key in keys:
        values=[snapshot.get(key) for snapshot in snapshots]
        if any(value != values[0] for value in values[1:]):
            changed.append({'key':key,'values':dict(zip(ids, values))})
    return {'items':items,'differences':{'changedKeys':[item['key'] for item in changed],'details':changed}}
