from fastapi import APIRouter, Depends, HTTPException, Query
import json
from hashlib import sha256
from datetime import datetime, timezone
from pydantic import AwareDatetime, TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.api.pagination import PublicPage
from app.services.order_window import order_window_sql
from app.services.adoption_baseline import lock_plan_writer
from app.security import get_current_user, require_permission, apply_workshop_scope, get_scope_types
from app.services.customer_grade import CUSTOMER_GRADE_WEIGHTS, save_customer_grade
from app.services.tooling_audit import record_route_changes, stored_tool_steps
from app.services.schedule_rules import scheduling_rule, grade_order
from app.services.ids import new_id
from app.services.process_wait import normalize_process_wait_hours, process_wait_hours
from app.services.workshop_binding import WORKSHOPS, validate_scope, normalize_resource_capability, normalize_dimension_range, process_workshops, valid_workshop, workshop_options
from app.services.device_capabilities import device_capability_items
from app.services.duration import route_step_timing, CANONICAL_DURATION_UNIT, duration_to_minutes

router=APIRouter(prefix='/aps',tags=['master-data'],dependencies=[Depends(lock_plan_writer)])
binding_revision_type = TypeAdapter(AwareDatetime)

@router.get('/customers')
def customers(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')),
              grade_settings: bool = False):
    if not grade_settings:
        rows = db.execute(text('''select c_customer_id,c_customer_code,c_customer_name,c_customer_grade,
            d_grade_effective_time,b_enabled from t_mst_customer_customer order by c_customer_code''')).mappings()
        return {'items': [dict(row) for row in rows]}

    # Older fixtures inherited the ERP source default, and replays can even
    # have a source timestamp. The reserved codes identify them in the ledger.
    fixture_codes = '^(C-(AUTO|UI-(TEST|CHECK))($|-)|C-(REPLAY|UNKNOWN)-|IDEMP-)'
    rows = db.execute(text('''select c.c_customer_id,c.c_customer_code,c.c_customer_name,c.c_customer_grade,
        c.d_grade_effective_time,c.b_enabled,c.c_source_system,c.d_source_update_time,
        grade_edit.d_create_time as d_grade_updated_time,
        coalesce(u.c_display_name,grade_edit.c_operator_id) as c_grade_updated_by
        from t_mst_customer_customer c
        left join lateral (
            select a.d_create_time,a.c_operator_id from t_aud_log_operation_log a
            where a.c_business_type='customer' and a.c_action_code='CUSTOMER_GRADE_UPDATE'
              and a.c_result_status='success' and a.c_business_id in (c.c_customer_id,c.c_customer_code)
            order by a.d_create_time desc,a.c_log_id desc limit 1
        ) grade_edit on true
        left join t_sys_base_user u on u.c_user_id=grade_edit.c_operator_id
        where c.b_enabled and c.c_customer_code !~* :fixtures and c.c_customer_id !~* :fixtures
        order by c.c_customer_code'''), {'fixtures': fixture_codes}).mappings()
    return {'items': [dict(row) for row in rows], 'gradeWeights': CUSTOMER_GRADE_WEIGHTS}


@router.post('/customers/{customer_id}/grade')
def update_customer_grade(customer_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    grade = str(payload.get('grade') or '').strip().upper()
    save_customer_grade(db, user['sub'], customer_id, grade, name=payload.get('customerName'), expected=payload.get('expectedGrade'))
    db.commit()
    return {'customerId':customer_id,'grade':grade,'status':'saved'}

@router.get('/products')
def products(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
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
def materials(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    """Fixed material choices come from synchronized product/inventory masters."""
    rows=db.execute(text('''select material_code, max(material_name) as material_name from (
        select c_material_code as material_code, c_material_code as material_name
        from t_mst_product_product where b_enabled=true and c_material_code is not null and trim(c_material_code)<>''
        union all
        select c_material_code, coalesce(c_material_name,c_material_code)
        from t_mst_material_inventory where c_material_code is not null and trim(c_material_code)<>''
    ) x group by material_code order by material_code''')).mappings().all()
    return {'items':[dict(row) for row in rows]}

DEVICE_DISPLAY_ORDER = """nullif(trim(r.j_capability_data->>'workArea'),'') collate aps_device_display_order nulls last,
    coalesce(nullif(r.c_resource_code,''),r.c_resource_id) collate aps_device_display_order,
    r.c_resource_code,r.c_resource_id"""


def _resource_items(db, scope_sql, scope_params):
    rows=db.execute(text(f'''select r.c_resource_id,r.c_resource_code,r.c_resource_name,r.c_workshop_code,r.c_resource_type,r.j_capability_data,r.c_resource_status,r.b_enabled,r.d_source_update_time,
        coalesce((select jsonb_agg(jsonb_build_object('bindingId',b.c_binding_id,'revision',coalesce(b.d_update_time,b.d_create_time),'processId',p.c_process_id,'processCode',p.c_process_code,'processName',p.c_process_name,'priority',b.n_priority,'standardTakt',b.n_standard_takt,'taktUnit',b.c_takt_unit,'prepMinutes',b.n_setup_minutes,'bindingData',b.j_binding_data) order by b.n_priority,p.c_process_code)
          from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
          where b.c_resource_id=r.c_resource_id and b.c_status='active' and p.c_status='active'),'[]'::jsonb) as process_bindings
        from t_res_base_resource r where {scope_sql} order by r.c_resource_code'''), scope_params).mappings().all()
    items=[]
    for row in rows:
        item=dict(row)
        capability=item.get('j_capability_data') or {}
        if isinstance(capability,str):
            try: capability=json.loads(capability)
            except Exception: capability={}
        if not isinstance(capability, dict):
            capability = {}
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
        item['j_capability_data']=capability
        item['workshopBindingStatus']='active' if valid_workshop(item.get('c_workshop_code')) else 'pending'
        item['sourceSystem']=source_system
        item['sourceUpdateTime']=item.get('d_source_update_time')
        items.append(item)
    return items


@router.get('/resources')
def resources(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    scope_sql, scope_params = apply_workshop_scope(db, user['sub'], 'MASTER_DATA_WRITE', column='r.c_workshop_code')
    return {'items': _resource_items(db, scope_sql, scope_params), 'workshops': workshop_options(db)}


@router.get('/device-capabilities', summary='查询设备与能力清单')
def device_capabilities(paging: PublicPage = Depends(), db: Session = Depends(get_db),
                        user=Depends(require_permission('DEVICE_CAPABILITY_VIEW', action='read'))):
    scope, params = apply_workshop_scope(db, user['sub'], 'DEVICE_CAPABILITY_VIEW', column='r.c_workshop_code')
    predicate, search = paging.sql_filter('code', 'c_resource_name', 'workshop', 'status')
    # Number the visible ledger before searching so a device keeps its displayed sequence.
    query = f"""with ledger as (
        select r.c_resource_id, coalesce(nullif(r.c_resource_code,''),r.c_resource_id) as code,
            r.c_resource_name, case when r.c_workshop_code=btrim(r.c_workshop_code)
                and length(r.c_workshop_code) between 1 and 64 and r.c_workshop_code not in ('待配置','全厂','全厂共享','—')
                then r.c_workshop_code else '待配置' end as workshop,
            case r.c_resource_status when 'offline' then '关机' when 'maintenance' then '维修' else '开机' end as status,
            row_number() over(order by {DEVICE_DISPLAY_ORDER}) as sequence
        from t_res_base_resource r where ({scope}) and r.b_enabled is not false and
            coalesce(nullif(r.j_capability_data->>'sourceSystem',''),nullif(r.j_capability_data->>'source_system',''),
                case when left(r.c_resource_code,8)='R-REPLAY' then '联试/回放数据' else '' end)<>'联试/回放数据'
    ), matches as (select * from ledger where {predicate})
    select totals.total, page.c_resource_id, page.sequence
    from (select count(*) as total from matches) totals left join
        (select * from matches order by sequence limit :limit offset :offset) page on true
    order by page.sequence"""
    page = db.execute(text(query), {**params, **search, **paging.bounds()}).mappings().all()
    positions = {row['c_resource_id']: row['sequence'] for row in page if row['c_resource_id'] is not None}
    items = []
    if positions:
        rows = _resource_items(db, f"({scope}) and r.c_resource_id=any(:ids)", {**params, 'ids': list(positions)})
        rows.sort(key=lambda row: positions[row['c_resource_id']])
        for row in rows:
            row['sequence'] = positions[row['c_resource_id']]
        catalog = dict(db.execute(text("""select c_process_code,max(c_process_name)
            from t_mst_route_process group by c_process_code""")).all())
        items = device_capability_items(rows, catalog)
    return {**paging.metadata(page[0]['total']), 'items': items}


@router.get('/process-workshops')
def list_process_workshops(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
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
def processes(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    # Return ERP route processes plus explicitly maintained equipment processes.
    rows=db.execute(text('''with route_catalog as (
        select coalesce(min(lp.c_process_id),min(p.c_process_id)) as c_process_id,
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
      )
      select * from route_catalog
      union all
      select lp.c_process_id,lp.c_process_code,lp.c_process_name,lp.c_process_type,lp.c_status,
        lp.c_description,w.c_workshop_code,coalesce(w.c_status,'pending'),
        (select count(*) from t_res_process_binding b where b.c_process_id=lp.c_process_id and b.c_status='active')
      from t_mst_local_process lp
      left join t_mst_process_workshop w on w.c_process_code=lp.c_process_code
      where lp.c_status='active' and lp.c_process_type='equipment'
        and not exists (select 1 from route_catalog r where r.c_process_code=lp.c_process_code)
      order by c_process_code''')).mappings().all()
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
def resource_process_bindings(resource_id: str, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    rows=db.execute(text('''select b.c_binding_id,p.c_process_id,p.c_process_code,p.c_process_name,b.n_priority,b.c_status,
        b.n_standard_takt,b.c_takt_unit,b.n_setup_minutes,b.j_binding_data
        from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
        where (b.c_resource_id=:id or b.c_resource_id=(select c_resource_id from t_res_base_resource where c_resource_code=:id limit 1))
          and b.c_status='active' order by b.n_priority,p.c_process_code'''), {'id':resource_id}).mappings().all()
    return {'items':[dict(x) for x in rows]}


def _binding_parameters(payload: dict, current=None):
    """Normalize device-level takt/setup values before writing the binding."""
    current = current or {}
    raw_takt = payload.get('standardTakt', payload.get('n_standard_takt', current.get('n_standard_takt')))
    raw_unit = payload.get('taktUnit', payload.get('c_takt_unit', current.get('c_takt_unit') or 'piece/hour'))
    raw_prep = payload.get('prepMinutes', payload.get('setupMinutes', payload.get('n_setup_minutes', current.get('n_setup_minutes') or 0)))
    try:
        takt = None if raw_takt in (None, '') else float(raw_takt)
        prep = float(raw_prep or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, detail={'code':'RESOURCE_PROCESS_TAKT_INVALID','message':'标准节拍和准备时间必须是数字'}) from exc
    if takt is not None and takt < 0:
        raise HTTPException(422, detail={'code':'RESOURCE_PROCESS_TAKT_INVALID','message':'标准节拍不能小于0'})
    if prep < 0:
        raise HTTPException(422, detail={'code':'RESOURCE_PROCESS_SETUP_INVALID','message':'工序准备时间不能小于0'})
    unit = str(raw_unit or 'piece/hour').strip() or 'piece/hour'
    # Validate the unit through the same conversion used by the scheduler.
    if takt is not None:
        try:
            duration_to_minutes(takt, unit)
        except ValueError as exc:
            raise HTTPException(422, detail={'code':'RESOURCE_PROCESS_TAKT_UNIT_INVALID','message':str(exc)}) from exc
    return takt, unit, prep


def _binding_data(payload, current=None):
    extra = dict(payload.get('bindingData') or {})
    if 'processWaitHours' in payload or 'processWaitHours' in extra:
        try:
            extra['processWaitHours'] = normalize_process_wait_hours(
                payload.get('processWaitHours', extra.get('processWaitHours')))
        except (TypeError, ValueError, OverflowError) as exc:
            raise HTTPException(422, detail={'code': 'RESOURCE_PROCESS_WAIT_INVALID',
                'message': '工艺等待时间必须是有效的非负小时数'}) from exc
    if 'prepMinutes' in payload and (payload['prepMinutes'] is None or
                                   ((current or {}).get('j_binding_data') or {}).get('prepPending')):
        extra['prepPending'] = payload['prepMinutes'] is None
    return extra


def _bindable_process(db, reference, user_id):
    query = text("""select c_process_id,c_process_code,c_process_name from t_mst_local_process
        where (c_process_code=:ref or c_process_id=:ref) and c_status='active'
        order by (c_process_code=:ref) desc limit 1""")
    params = {'ref': reference}
    row = db.execute(query, params).mappings().first()
    if row:
        return row
    route = db.execute(text("""select c_process_code,c_process_name from t_mst_route_process
        where c_process_code=:ref or c_process_id=:ref
        order by (c_process_code=:ref) desc,c_process_id limit 1"""), params).mappings().first()
    if route:
        code = route['c_process_code']
        db.execute(text("""insert into t_mst_local_process
            (c_process_id,c_process_code,c_process_name,c_process_type,c_created_by)
            values(:id,:code,:name,'route',:user) on conflict(c_process_code) do nothing"""),
            {'id':_route_key('catalog', code), 'code':code, 'name':route['c_process_name'], 'user':user_id})
        row = db.execute(query, {'ref':code}).mappings().first()
        if row:
            return row
    raise HTTPException(422, detail={'code':'PROCESS_BINDING_REFERENCE_INVALID',
        'message':f'工序 {reference or "—"} 不存在或已停用，无法绑定设备'})

@router.post('/resources/{resource_id}/process-bindings')
def create_resource_process_binding(resource_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    resource=db.execute(text('select c_resource_id from t_res_base_resource where c_resource_id=:id or c_resource_code=:id limit 1'), {'id':resource_id}).scalar()
    if not resource:
        raise HTTPException(422,detail={'code':'PROCESS_BINDING_REFERENCE_INVALID','message':'设备不存在'})
    process_row = _bindable_process(db, str(payload.get('processCode') or payload.get('processId') or '').strip(), user['sub'])
    process, code = process_row['c_process_id'], process_row['c_process_code']
    resource_row=db.execute(text('select c_workshop_code,j_capability_data from t_res_base_resource where c_resource_id=:id'), {'id':resource}).mappings().one()
    validate_scope(db, resource_row['c_workshop_code'], [code])
    existing=db.execute(text('select n_standard_takt,c_takt_unit,n_setup_minutes,j_binding_data from t_res_process_binding where c_resource_id=:resource and c_process_id=:process'), {'resource':resource,'process':process}).mappings().first()
    takt, unit, prep = _binding_parameters(payload, existing)
    extra = _binding_data(payload, existing)
    bid=str(payload.get('bindingId') or new_id('resource-process'))
    priority = int(payload['priority']) if payload.get('priority') is not None else None
    try: bid=db.execute(text('''insert into t_res_process_binding(c_binding_id,c_resource_id,c_process_id,n_priority,c_created_by)
        values(:id,:resource,:process,coalesce(:priority,0),:user)
        on conflict(c_resource_id,c_process_id) do update set c_status='active',
            n_priority=coalesce(:priority,t_res_process_binding.n_priority),d_update_time=now()
        returning c_binding_id'''), {'id':bid,'resource':resource,'process':process,'priority':priority,'user':user['sub']}).scalar_one()
    except Exception as exc: db.rollback(); raise HTTPException(409,detail={'code':'PROCESS_BINDING_DUPLICATE','message':'设备已绑定此工序'}) from exc
    saved_data = db.execute(text("""update t_res_process_binding set n_standard_takt=:takt,c_takt_unit=:unit,n_setup_minutes=:prep,
        j_binding_data=coalesce(j_binding_data,'{}'::jsonb) || cast(:extra as jsonb),d_update_time=now()
        where c_binding_id=:id returning j_binding_data"""), {'id':bid,'takt':takt,'unit':unit,'prep':prep,'extra':json.dumps(extra, ensure_ascii=False)}).scalar_one()
    db.execute(text("""update t_res_base_resource r set j_capability_data=coalesce(j_capability_data,'{}'::jsonb) || jsonb_build_object('processCodes',
        (select coalesce(jsonb_agg(p.c_process_code),'[]'::jsonb) from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
        where b.c_resource_id=r.c_resource_id and b.c_status='active')),d_update_time=now() where r.c_resource_id=:id"""), {'id':resource})
    if 'dimensionRange' in payload:
        dimension_range = normalize_dimension_range(payload.get('dimensionRange'))
        db.execute(text("""update t_res_base_resource
            set j_capability_data=coalesce(j_capability_data,'{}'::jsonb) || jsonb_build_object('dimensionRange', cast(:dimension_range as jsonb)),d_update_time=now()
            where c_resource_id=:id"""), {'id':resource, 'dimension_range':json.dumps(dimension_range, ensure_ascii=False)})
    db.commit(); return {'bindingId':bid,'processWaitHours':process_wait_hours(saved_data),'status':'created'}


@router.put('/resources/process-bindings/{binding_id}')
def update_resource_process_binding(binding_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before=db.execute(text('''select b.*,p.c_process_code,p.c_process_name,r.c_resource_code
        from t_res_process_binding b join t_mst_local_process p on p.c_process_id=b.c_process_id
        join t_res_base_resource r on r.c_resource_id=b.c_resource_id where b.c_binding_id=:id and b.c_status='active' limit 1 for update of b'''), {'id':binding_id}).mappings().first()
    if not before:
        raise HTTPException(404, detail={'code':'PROCESS_BINDING_NOT_FOUND','message':'设备工序绑定不存在'})
    if 'expectedRevision' in payload:
        revision = before['d_update_time'] or before['d_create_time']
        raw_revision = payload['expectedRevision']
        expected = None
        if isinstance(raw_revision, str):
            try:
                # PostgreSQL omits trailing zeros from JSON timestamps.
                expected = binding_revision_type.validate_python(raw_revision)
            except ValidationError:
                pass
        if not revision or expected != revision:
            raise HTTPException(409, detail={'code':'BINDING_CHANGED','message':'机台节拍已由其他人修改，请重新打开并核对最新值'})
    takt, unit, prep = _binding_parameters(payload, before)
    extra = _binding_data(payload, before)
    saved_data = db.execute(text('''update t_res_process_binding set n_standard_takt=:takt,c_takt_unit=:unit,n_setup_minutes=:prep,
        j_binding_data=coalesce(j_binding_data,'{}'::jsonb) || cast(:extra as jsonb),d_update_time=now()
        where c_binding_id=:id returning j_binding_data'''), {'id':binding_id,'takt':takt,'unit':unit,'prep':prep,'extra':json.dumps(extra, ensure_ascii=False)}).scalar_one()
    if 'dimensionRange' in payload:
        dimension_range = normalize_dimension_range(payload.get('dimensionRange'))
        db.execute(text("""update t_res_base_resource
            set j_capability_data=coalesce(j_capability_data,'{}'::jsonb) || jsonb_build_object('dimensionRange', cast(:dimension_range as jsonb)),d_update_time=now()
            where c_resource_id=:id"""), {'id':before['c_resource_id'], 'dimension_range':json.dumps(dimension_range, ensure_ascii=False)})
    db.execute(text("""insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values(:log,:user,'RESOURCE_PROCESS_BINDING_UPDATE','resource_process_binding',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""), {'log':new_id('audit'),'user':user['sub'],'id':binding_id,'before':json.dumps(dict(before),default=str),'after':json.dumps(payload,ensure_ascii=False)})
    db.commit()
    return {'bindingId':binding_id,'standardTakt':takt,'taktUnit':unit,'prepMinutes':prep,
            'processWaitHours':process_wait_hours(saved_data),'status':'updated'}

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
    db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')),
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
    existing_rows=db.execute(text('''select b.c_process_id,b.n_standard_takt,b.c_takt_unit,b.n_setup_minutes,b.j_binding_data
        from t_res_process_binding b where b.c_resource_id=:id'''), {'id':resource_id}).mappings().all()
    existing={str(row['c_process_id']):row for row in existing_rows}
    db.execute(text("update t_res_process_binding set c_status='disabled',d_update_time=now() where c_resource_id=:id"), {'id':resource_id})
    priorities=capability.get('processPriorities') or {}
    binding_parameters={str(item.get('processId') or item.get('processCode')):item for item in (capability.get('processBindings') or []) if isinstance(item,dict)}
    requested_codes = capability.get('processCodes') or []
    actual_codes = []
    for reference in requested_codes:
        process = _bindable_process(db, reference, user_id)
        code = process['c_process_code']
        if code in actual_codes:
            continue
        actual_codes.append(code)
        old=existing.get(str(process['c_process_id'])) or {}
        supplied=binding_parameters.get(str(process['c_process_id'])) or binding_parameters.get(code) or binding_parameters.get(reference) or {}
        takt,unit,prep=_binding_parameters(supplied,old)
        db.execute(text("""insert into t_res_process_binding(c_binding_id,c_resource_id,c_process_id,n_priority,c_created_by,
                n_standard_takt,c_takt_unit,n_setup_minutes,j_binding_data)
            values(:id,:resource,:process,:priority,:user,:takt,:unit,:prep,cast(:extra as jsonb))
            on conflict(c_resource_id,c_process_id) do update set
            c_status='active',n_priority=excluded.n_priority,n_standard_takt=:takt,c_takt_unit=:unit,n_setup_minutes=:prep,
            j_binding_data=coalesce(t_res_process_binding.j_binding_data,'{}'::jsonb) || cast(:extra as jsonb),d_update_time=now()"""),
            {'id':new_id('resource-process'),'resource':resource_id,'process':process['c_process_id'],
             'priority':int(priorities.get(code) or priorities.get(reference) or priorities.get(process['c_process_name']) or 0),'user':user_id,
             'takt':takt,'unit':unit,'prep':prep,'extra':json.dumps(_binding_data(supplied,old),ensure_ascii=False)})
    if actual_codes != requested_codes:
        db.execute(text("""update t_res_base_resource set j_capability_data =
            j_capability_data || jsonb_build_object('processCodes',cast(:codes as jsonb))
            where c_resource_id=:id"""), {'id':resource_id, 'codes':json.dumps(actual_codes)})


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
    capability_payload = payload.get('capability') if isinstance(payload.get('capability'), dict) else {}
    merged_capability = {**dict(before['j_capability_data'] or {}), **capability_payload}
    process_keys = ('processCodes', 'processCode', 'processes', 'process_code', 'process')
    # A supplied process list replaces the old list even if legacy keys differ.
    if any(key in capability_payload for key in process_keys):
        for key in process_keys:
            if key not in capability_payload:
                merged_capability.pop(key, None)
    if 'sizeRange' in capability_payload and 'dimensionRange' not in capability_payload:
        merged_capability['dimensionRange'] = capability_payload['sizeRange']
    capability = normalize_resource_capability(db, merged_capability)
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
    # Capability-only edits, such as dimension limits, must preserve the
    # existing process bindings. Rebuild bindings only when the caller sent
    # binding/process fields explicitly.
    if any(key in capability_payload for key in (*process_keys, 'processBindings', 'processPriorities')):
        _replace_resource_bindings(db, before['c_resource_id'], capability, user['sub'])
    db.commit(); return {'resourceId':before['c_resource_id'],'status':'updated'}

@router.get('/resource-areas')
def resource_areas(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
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

@router.put('/products/{product_id}/schedule-route')
def bind_product_route(product_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    from app.services.adoption_baseline import lock_adoption_state
    lock_adoption_state(db)
    route = db.execute(text("""select c_route_id,c_route_code from t_mst_route_process_route
        where c_route_id=:id and c_route_status='active' for share"""), {'id':payload.get('routeId')}).mappings().first()
    if not route:
        raise HTTPException(409, detail={'code':'ROUTE_NOT_FOUND','message':'所选路线已变更，请重新选择'})
    from app.api.orders import _require_order_scope
    orders=db.execute(text('''select c_order_id,c_customer_id from t_ord_base_production_order
        where c_order_id=any(:ids) order by c_order_id for update'''),{'ids':payload.get('orderIds') or []}).mappings()
    for order in orders:
        _require_order_scope(db,user['sub'],order)
    target = db.execute(text("""update t_ord_base_production_order set c_route_id=:route,c_route_code=:code,
            n_expected_version=n_expected_version+1,d_update_time=now()
        where c_product_id=:product and c_order_id=any(:ids) and nullif(c_route_id,'') is null and not b_source_excluded
            and c_order_status not in ('cancelled','completed','scheduled','dispatched','running')
        returning c_order_id"""), {'route':route['c_route_id'],'code':route['c_route_code'],
            'ids':payload.get('orderIds') or [],'product': product_id}).scalars().all()
    if set(target)!=set(payload.get('orderIds') or []) or not target:
        raise HTTPException(409, detail={'code':'ROUTE_BINDING_CHANGED','message':'订单或路线关联已更新，请重新检查'})
    db.execute(text('''insert into t_mst_product_schedule_route values (:product,:route)
        on conflict(c_product_id) do update set c_route_id=excluded.c_route_id'''),
        {'product':product_id,'route':route['c_route_id']})
    db.commit()
    return {'productId':product_id,'routeId':route['c_route_id'],'orderIds':target}


@router.get('/routes')
def routes(db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')), pool_only: bool=False):
    if not pool_only:
        rows=db.execute(text('select c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data from t_mst_route_process_route order by c_route_code,c_route_version')).mappings().all()
        return {'items':[dict(x) for x in rows]}
    return _pool_routes(db)


def _pool_routes(db: Session) -> dict:
    """Read the whole plan pool, preserving each order's explicit route choice.

    This projection is read-only: it never recalculates readiness or imports
    routes. Its order/material labels use the same rules as the pool list.
    """
    rows=db.execute(text(f'''with pool as (
        select o.c_order_id,o.c_order_no,o.c_order_line_no,o.c_product_id,o.c_specification,
            o.c_order_status,o.c_route_id,o.c_route_code,
            count(*) over (partition by coalesce(o.c_order_no,o.c_order_id)) as line_count,
            row_number() over (partition by coalesce(o.c_order_no,o.c_order_id) order by o.c_order_id) as line_index
        from t_ord_base_production_order o where o.c_order_status <> 'source_excluded' and o.b_source_excluded=false
          and {order_window_sql('o')}
    )
    select o.c_order_id,o.c_order_no,o.c_order_line_no,o.line_count,o.line_index,
        o.c_product_id,coalesce(p.c_product_name,o.c_product_id) as c_product_name,
        coalesce(o.c_specification,p.c_specification) as c_specification,o.c_order_status,
        r.c_route_id,r.c_route_code,r.c_route_version,r.c_product_id as route_product_id,
        r.c_route_status,r.j_route_data
    from pool o
    left join t_mst_product_product p on p.c_product_id=o.c_product_id or p.c_product_code=o.c_product_id
    left join lateral (
        select r.* from (
            select r.* from t_mst_route_process_route r where r.c_route_id=nullif(o.c_route_id,'')
            union all
            select r.* from t_mst_route_process_route r
            where nullif(o.c_route_id,'') is null and r.c_route_code=nullif(o.c_route_code,'')
            union all
            select r.* from t_mst_route_process_route r
            where nullif(o.c_route_id,'') is null and nullif(o.c_route_code,'') is null
              and r.c_route_status='active' and r.c_product_id in (o.c_product_id,p.c_product_id,p.c_product_code)
        ) r
        where (r.c_product_id is null or r.c_product_id in (o.c_product_id,p.c_product_id,p.c_product_code))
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
        order['c_order_display_no'] = base
        order['legacy_route_order_key'] = f'{base}-{line}' if row['line_count'] > 1 else base
        orders.append(order)
        if row['c_route_id'] is not None:
            items.setdefault(row['c_route_id'],{
                **{key:row[key] for key in ('c_route_id','c_route_code','c_route_version','c_route_status','j_route_data')},
                'c_product_id':row['route_product_id'],
            })
    missing_rows = [rid for rid, route in items.items() if not (route.get('j_route_data') or {}).get('processes')]
    for rid, steps in _stored_route_steps(db, missing_rows).items():
        items[rid]['j_route_data'] = {**(items[rid]['j_route_data'] or {}), 'processes': steps}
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
    # Only the standard variant belongs in the shared route master. Order-specific
    # overrides stay in the variant snapshot and are applied for that order.
    standard_takt = ((variants[0].get('config') or {}).get('takt') or {}) if variants else {}
    normalized: list[dict] = []
    seen_ids: set[str] = set()
    for index, item in enumerate(raw):
        item = item if isinstance(item, dict) else {'processName': str(item)}
        name = str(item.get('processName') or item.get('name') or item.get('processCode') or '').strip()
        code = str(item.get('processCode') or item.get('code') or f'OP-{index + 1:03d}').strip()
        if not name or not code:
            raise HTTPException(422, detail={'code': 'ROUTE_PROCESS_REQUIRED', 'message': '工序编码和工序名称不能为空'})
        process_id = str(item.get('processId') or f'{route_id}-{code}')
        if len(process_id) > 64:
            process_id = _route_key('process', route_id, process_id)
        if process_id in seen_ids:
            raise HTTPException(422, detail={'code': 'ROUTE_PROCESS_DUPLICATE', 'message': f'工序行标识重复：{code}'})
        seen_ids.add(process_id)
        raw_duration = item.get('standardDuration')
        if raw_duration is None:
            raw_duration = item.get('durationMinutes')
        duration_unit = item.get('durationUnit') or CANONICAL_DURATION_UNIT
        duration = raw_duration
        takt = standard_takt.get(code, standard_takt.get(name)) or {}
        timing = route_step_timing(takt)
        if timing.get('ratePerHour'):
            duration = 60 / timing['ratePerHour']
            duration_unit = CANONICAL_DURATION_UNIT
        elif duration is None or str(duration) in ('0', '0.0'):
            duration = takt.get('standardDuration') or takt.get('durationMinutes') or duration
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
        constraints = {**constraints, **timing}
        if timing.get('ratePerHour'):
            constraints['durationQuality'] = 'CONFIGURED'
        if duration_minutes <= 0 and allow_incomplete:
            constraints = {**constraints, 'durationQuality': 'MISSING', 'durationSource': constraints.get('durationSource') or 'APS_IMPLEMENTATION_PENDING'}
        if str(duration_unit).strip().lower() not in {'minute', 'minutes', 'min', 'm', '分钟', '分', 'minute/order', '分钟/工单'}:
            constraints = {**constraints, 'durationSourceUnit': str(duration_unit)}
        normalized.append({
            'processId': process_id,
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

def _stored_route_steps(db, route_ids):
    result = {}
    if route_ids:
        rows = db.execute(text("""select c_route_id,c_process_id as "processId",c_process_code as "processCode",
            c_process_name as "processName",n_sequence_no as "sequenceNo",b_required as required,
            n_standard_duration as "standardDuration",c_duration_unit as "durationUnit",j_process_constraints as constraints
            from t_mst_route_process where c_route_id=any(:ids) order by c_route_id,n_sequence_no"""),
            {'ids':route_ids}).mappings()
        for row in rows:
            step = dict(row)
            result.setdefault(step.pop('c_route_id'), []).append(step)
    return result


def _route_key(prefix, *values):
    raw = json.dumps(values, ensure_ascii=False).encode()
    return prefix + '-' + sha256(raw).hexdigest()[:40]


def _write_process_rows(db, route_id, processes):
    incoming = {item['processId'] for item in processes}
    existing = set(db.execute(text('select c_process_id from t_mst_route_process where c_route_id=:route'),
                              {'route': route_id}).scalars())
    stale = existing - incoming
    if stale:
        # Preserve FK-by-ID lookups from historical tasks, without exposing deleted steps on this route.
        db.execute(text("""update t_mst_route_process set c_route_id='retired-' || md5(:route || ':' || c_process_id)
            where c_route_id=:route and c_process_id=any(:ids)"""), {'route': route_id, 'ids': list(stale)})
    if incoming:
        foreign = db.execute(text("""select c_process_id from t_mst_route_process where c_process_id=any(:ids)
            and c_route_id<>:route and c_route_id<>('retired-' || md5(:route || ':' || c_process_id)) limit 1"""),
            {'ids':list(incoming), 'route':route_id}).scalar()
        if foreign:
            raise HTTPException(409, detail={'code':'PROCESS_ROUTE_CONFLICT','message':'工序行标识已经属于其他路线，请刷新工艺配置'})
    # Vacate the unique sequence slots before assigning the new positive order.
    if existing & incoming:
        db.execute(text('update t_mst_route_process set n_sequence_no=-n_sequence_no where c_route_id=:route'),
                   {'route': route_id})
    for item in processes:
        db.execute(text('''insert into t_mst_route_process
            (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,
             n_standard_duration,c_duration_unit,j_process_constraints,d_source_update_time,b_manual_override)
            values(:id,:route,:code,:name,:seq,:required,:duration,:unit,cast(:constraints as jsonb),null,true)
            on conflict(c_process_id) do update set
              c_route_id=excluded.c_route_id,c_process_code=excluded.c_process_code,
              c_process_name=excluded.c_process_name,n_sequence_no=excluded.n_sequence_no,
              b_required=excluded.b_required,n_standard_duration=excluded.n_standard_duration,
              c_duration_unit=excluded.c_duration_unit,j_process_constraints=excluded.j_process_constraints,
              d_source_update_time=null,b_manual_override=true,d_update_time=now()'''), {
            'id': item['processId'], 'route': route_id, 'code': item['processCode'],
            'name': item['processName'], 'seq': item['sequenceNo'], 'required': item['required'],
            'duration': item['standardDuration'], 'unit': item['durationUnit'],
            'constraints': json.dumps(item['constraints'], ensure_ascii=False, default=str),
        })
        db.execute(text("""insert into t_mst_local_process
            (c_process_id,c_process_code,c_process_name,c_process_type,c_status,c_created_by)
            values (:id,:code,:name,'route','active','APS') on conflict(c_process_code) do nothing"""),
            {'id': _route_key('catalog', item['processCode']), 'code':item['processCode'], 'name':item['processName']})


def _save_route_data(db, route_id, incoming, previous, *, write_standard=True):
    if previous and not previous.get('processes'):
        rows = _stored_route_steps(db, [route_id]).get(route_id)
        if rows:
            previous = {**previous, 'processes':rows}
    data = {**previous, **incoming}
    if 'processes' not in data and 'structure' not in data:
        return data
    if write_standard:
        standard = _route_process_payload(route_id, data)
        _write_process_rows(db, route_id, standard)
    else:
        standard = previous.get('processes') or []
        if not standard or any(not isinstance(step, dict) or not step.get('processName') for step in standard):
            standard = _route_process_payload(route_id, {**previous, 'allowIncomplete':True})
        data['structureManaged'] = bool(previous.get('structureManaged'))
        if data.get('variants'):
            base = data['variants'][0]
            previous_base = (previous.get('variants') or [{}])[0]
            base['config'] = previous_base.get('config') or {}
    data.update(processes=standard, structure=[step['processName'] for step in standard])
    variants = data.get('variants') or []
    previous_variants = {v.get('code'): v for v in previous.get('variants', [])}
    codes, bound = set(), set()
    for index, variant in enumerate(variants):
        code = variant.get('code')
        if not code or code in codes:
            raise HTTPException(422, detail={'message':'配置编码不能为空或重复'})
        codes.add(code)
        if index == 0:
            variant.pop('processes', None)
            variant.pop('routeId', None)
            continue
        orders = set(variant.get('orders') or [])
        if orders & bound:
            raise HTTPException(422, detail={'message':'同一订单只能关联一个工艺变体'})
        bound.update(orders)
        stored = previous_variants.get(code, {})
        # Freeze a legacy config-only variant against its original standard structure on its first edit.
        steps = variant.get('processes', stored.get('processes', previous.get('processes', standard)))
        if not steps:
            raise HTTPException(422, detail={'message':'变体至少需要一道工序'})
        private_route = _route_key('variant', route_id, code)
        private_steps = _route_process_payload(private_route, {'processes':steps, 'variants':[variant],
                                                              'allowIncomplete':data.get('allowIncomplete')})
        existing_ids = {p['processId'] for p in stored.get('processes', [])} if stored.get('routeId') == private_route else set()
        for step in private_steps:
            pid = step['processId']
            if pid not in existing_ids:
                step['processId'] = _route_key('step', private_route, pid)
        _write_process_rows(db, private_route, private_steps)
        variant.update(routeId=private_route, processes=private_steps)
    for code in previous_variants.keys() - codes:
        if previous_variants[code].get('routeId') == _route_key('variant', route_id, code):
            _write_process_rows(db, _route_key('variant', route_id, code), [])
    data['configRevision'] = int(previous.get('configRevision') or 0) + 1
    return data


@router.post('/routes')
def create_route(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    route_id = str(payload.get('routeId') or new_id('route'))
    code = str(payload.get('routeCode') or route_id)
    data = _save_route_data(db, route_id, payload.get('routeData') or {}, {})
    db.execute(text("""insert into t_mst_route_process_route(c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data)
        values(:id,:code,:version,:product,:status,cast(:data as jsonb))"""),
        {'id':route_id,'code':code,'version':payload.get('version','V1.0'),'product':payload.get('productId'),
         'status':payload.get('status','active'),'data':json.dumps(data, ensure_ascii=False,default=str)})
    record_route_changes(db, user, code, {}, data)
    db.commit()
    return {'routeId':route_id,'routeCode':code,'routeData':data,'status':'saved'}


@router.put('/routes/{route_id}')
def update_route(route_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    route = db.execute(text("""select c_route_id,c_route_code,j_route_data from t_mst_route_process_route
        where c_route_id=:id or c_route_code=:id order by (c_route_id=:id) desc,c_route_version desc limit 1 for update"""),
        {'id':route_id}).mappings().first()
    if not route:
        raise HTTPException(404, detail={'code':'ROUTE_NOT_FOUND','message':'工艺路线不存在'})
    previous = route['j_route_data'] or {}
    if 'expectedRevision' in payload and payload['expectedRevision'] != int(previous.get('configRevision') or 0):
        raise HTTPException(409, detail={'code':'ROUTE_CONFIG_CHANGED','message':'该工艺已由他人更新，请刷新后重新编辑'})
    route_id = route['c_route_id']
    audit_before = previous if previous.get('processes') else {**previous, 'processes':stored_tool_steps(db, route_id)}
    data = _save_route_data(db, route_id, payload.get('routeData') or {}, previous,
                            write_standard=payload.get('writeStandard', True))
    db.execute(text("""update t_mst_route_process_route set c_route_code=coalesce(:code,c_route_code),
        c_product_id=coalesce(:product,c_product_id),c_route_status=coalesce(:status,c_route_status),
        j_route_data=cast(:data as jsonb),d_update_time=now() where c_route_id=:id"""),
        {'id':route_id,'code':payload.get('routeCode'),'product':payload.get('productId'),'status':payload.get('status'),
         'data':json.dumps(data,ensure_ascii=False,default=str)})
    record_route_changes(db, user, payload.get('routeCode') or route['c_route_code'], audit_before, data)
    db.commit()
    return {'routeId':route_id,'processes':len(data.get('processes', [])),'routeData':data,'status':'saved'}

@router.get('/rules')
def rules(db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_PARAM_VIEW', action='read'))):
    rows=db.execute(text('select c_rule_version_id,c_rule_version_no,c_rule_status,j_rule_snapshot,c_created_by,d_published_time,d_create_time from t_cfg_rule_schedule_rule_version order by d_create_time desc')).mappings().all(); return {'items':[dict(x) for x in rows]}

@router.post('/rules')
def save_rule(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('RULE_PUBLISH'))):
    db.execute(text("select pg_advisory_xact_lock(hashtext('aps:rule-publish'))"))
    current = scheduling_rule(db)
    if current['c_rule_version_id'] != payload.get('baseVersionId'):
        raise HTTPException(409, detail={'code':'RULE_BASE_CHANGED','message':'其他计划员已发布新规则，请刷新后核对。'})
    order = grade_order(payload)
    if not isinstance(payload.get('automaticRolling'), bool):
        raise HTTPException(422, detail={'code':'RULE_ROLLING_INVALID','message':'请选择是否允许定时滚动。'})
    snapshot = {**current['j_rule_snapshot'], 'gradeOrder':order, 'automaticRolling':payload['automaticRolling']}
    if snapshot == current['j_rule_snapshot']:
        return {'ruleVersionId':current['c_rule_version_id'],'status':'published','snapshot':snapshot}
    version = new_id('rule')
    number = db.execute(text("""select coalesce(max(substring(c_rule_version_no from '^V([0-9]+)')::numeric),0)+1
        from t_cfg_rule_schedule_rule_version""")).scalar_one()
    db.execute(text("""insert into t_cfg_rule_schedule_rule_version
        (c_rule_version_id,c_rule_version_no,c_rule_status,c_created_by,j_rule_snapshot)
        values(:id,:no,'draft',:user,cast(:snapshot as jsonb))"""),
        {'id':version, 'no':f'V{number}.0','user':user['sub'],'snapshot':json.dumps(snapshot)})
    return publish_rule(version, db, user)


@router.post('/rules/{rule_id}/publish')
def publish_rule(rule_id: str, db: Session=Depends(get_db), user=Depends(require_permission('RULE_PUBLISH'))):
    db.execute(text("select pg_advisory_xact_lock(hashtext('aps:rule-publish'))"))
    row=db.execute(text('select * from t_cfg_rule_schedule_rule_version where c_rule_version_id=:id for update'),{'id':rule_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'RULE_NOT_FOUND','message':'规则版本不存在'})
    snapshot=row.get('j_rule_snapshot') or {}
    if not isinstance(snapshot, dict) or not snapshot:
        raise HTTPException(422, detail={'code':'RULE_SNAPSHOT_REQUIRED','message':'规则发布必须包含完整参数快照'})
    grade_order(snapshot)
    if row['c_rule_status'] == 'archived':
        raise HTTPException(409, detail={'code':'RULE_ARCHIVED','message':'历史版本请复制参数后发布为新版本。'})
    if 'dueToleranceDays' in snapshot and (not isinstance(snapshot['dueToleranceDays'], (int,float)) or snapshot['dueToleranceDays'] < 0):
        raise HTTPException(422, detail={'code':'RULE_DUE_TOLERANCE_INVALID','message':'交期容差必须为非负数'})
    db.execute(text("update t_cfg_rule_schedule_rule_version set c_rule_status='archived' where c_rule_status='published' and c_rule_version_id<>:id"),{'id':rule_id})
    db.execute(text("update t_cfg_rule_schedule_rule_version set c_rule_status='published',d_published_time=now(),d_update_time=now() where c_rule_version_id=:id"),{'id':rule_id})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status) values(:log,:user,'RULE_PUBLISH','rule',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':rule_id,'before':json.dumps({'status':row['c_rule_status'],'snapshot':row['j_rule_snapshot']},default=str),'after':json.dumps({'status':'published','snapshot':snapshot},default=str)})
    db.commit(); return {'ruleVersionId':rule_id,'status':'published','snapshot':snapshot}

@router.get('/audit')
def audit(db: Session=Depends(get_db), user=Depends(require_permission('AUDIT', action='read'))):
    grants=get_scope_types(db, user['sub'], 'AUDIT', 'read')
    scope_types={str(g.get('c_scope_type') or 'all') for g in grants}
    clauses=[]; params={}
    if 'all' in scope_types:
        clauses.append('1=1')
    if 'business' in scope_types:
        # Business audit excludes identity/permission administration and the
        # interface trail.  Keep the allow-list explicit so a newly added IAM
        # event cannot accidentally become visible to business users.
        clauses.append("c_business_type in ('production_order','schedule_task','schedule_version','risk','rule','evaluation','customer','product','process','route','resource','resource_area','tooling','outsource','plan','execution','order','task_adjustment')")
    if 'self' in scope_types:
        clauses.append('c_operator_id=:audit_user')
        params['audit_user']=user['sub']
    if 'interface' in scope_types:
        clauses.append("(c_business_type in ('interface_log','mes_compensation','mes_dispatch') or c_action_code ilike 'MES_%' or c_action_code ilike '%INTERFACE%')")
    if 'customer' in scope_types:
        # Customer-scoped audit grants are uncommon, but retaining only events
        # whose payload carries a matching customer id fails closed when the
        # log has no customer context.
        customer_sql, customer_params = _audit_customer_scope(db, user['sub'])
        clauses.append(customer_sql)
        params.update(customer_params)
    predicate=' or '.join(f'({clause})' for clause in clauses) or '1=0'
    rows=db.execute(text(f'''select c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status,c_failure_reason,d_create_time
        from t_aud_log_operation_log where {predicate} order by d_create_time desc limit 200'''), params).mappings().all()
    return {'items':[dict(x) for x in rows]}


def _audit_customer_scope(db: Session, user_id: str) -> tuple[str, dict]:
    """Build a JSON customer predicate for optional customer-scoped audits."""
    rows=db.execute(text("""select c_scope_value from t_sys_acl_scope_binding
        where c_scope_type='customer' and coalesce(b_enabled,true)=true
          and ((c_principal_type='user' and c_principal_id=:user_id)
            or (c_principal_type='role' and c_principal_id in
              (select c_role_id from t_sys_acl_user_role where c_user_id=:user_id and coalesce(b_enabled,true)=true)))"""), {'user_id':user_id}).scalars().all()
    values=[str(v) for v in rows]
    if '*' in values:
        return "(j_before_data ? 'c_customer_id' or j_after_data ? 'c_customer_id')", {}
    if not values:
        return '1=0', {}
    params={f'audit_customer_{i}':value for i,value in enumerate(sorted(set(values)))}
    refs=', '.join(':'+key for key in params)
    return f"(j_before_data->>'c_customer_id' in ({refs}) or j_after_data->>'c_customer_id' in ({refs}) or j_before_data->>'customerId' in ({refs}) or j_after_data->>'customerId' in ({refs}))", params

@router.get('/permissions/summary')
def permission_summary(db: Session=Depends(get_db), user=Depends(require_permission('AUDIT', action='read'))):
    """Return live ACL counters used by the settings permission view.

    The page must not display hard-coded permission metrics: roles/users and the
    latest permission audit entry are all read from the same ACL/audit tables as
    the authorization middleware.
    """
    role_count = db.execute(text("select count(*) from t_sys_base_role where b_enabled=true")).scalar() or 0
    user_count = db.execute(text("select count(*) from t_sys_base_user where b_enabled=true and c_user_status='active'")).scalar() or 0
    high_risk = db.execute(text("""
        select count(*) from t_sys_acl_permission_catalog
        where b_enabled=true and c_risk_level in ('high','critical')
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
def compare_rules(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('SCHEDULE_PARAM_VIEW', action='read'))):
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
