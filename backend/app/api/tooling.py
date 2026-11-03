import json
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.workshop_binding import validate_scope, resolve_process_codes, as_list

router = APIRouter(prefix='/aps/tooling', tags=['tooling'])

def _audit(db, user, action, business_id, before=None, after=None):
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_before_data,j_after_data,c_result_status)
        values (:log,:user,:action,'tooling',:id,cast(:before as jsonb),cast(:after as jsonb),'success')"""), {
        'log': new_id('audit'), 'user': user.get('sub') if isinstance(user, dict) else str(user),
        'action': action, 'id': str(business_id),
        'before': json.dumps(before, ensure_ascii=False, default=str) if before is not None else None,
        'after': json.dumps(after, ensure_ascii=False, default=str) if after is not None else None,
    })

def _json(value, default):
    if isinstance(value, str):
        try: return json.loads(value)
        except Exception: return default
    return value if value is not None else default

def _process_master(db: Session, value: str):
    value=str(value or '').strip()
    row=db.execute(text('''select c_process_id,c_process_code,c_process_name from t_mst_local_process
        where c_process_id=:value or c_process_code=:value or c_process_name=:value and c_status='active'
        order by c_process_id limit 1'''), {'value':value}).mappings().first()
    if not row:
        row=db.execute(text('''select c_process_id,c_process_code,c_process_name from t_mst_route_process
            where c_process_id=:value or c_process_code=:value or c_process_name=:value
            order by c_process_id limit 1'''), {'value':value}).mappings().first()
    # 兼容旧版 API 调用：外部导入携带新工序时自动建立本地主数据，之后页面可继续编辑/停用。
    if not row and value:
        pid=new_id('process')
        db.execute(text('''insert into t_mst_local_process(c_process_id,c_process_code,c_process_name,c_created_by)
            values(:id,:code,:name,'IMPORT') on conflict(c_process_code) do nothing'''), {'id':pid,'code':value,'name':value})
        row=db.execute(text('select c_process_id,c_process_code,c_process_name from t_mst_local_process where c_process_code=:value'), {'value':value}).mappings().first()
    if not row:
        raise HTTPException(422,detail={'code':'PROCESS_NOT_FOUND','message':f'适用工序不存在：{value}'})
    return row

def _tool_scope(db, payload, before=None):
    before = before or {}
    extra = {**_json(before.get('j_extra_data'), {}), **(payload.get('extra') or {})}
    workshop = payload.get('workshop', before.get('c_workshop_code'))
    codes = resolve_process_codes(db, payload.get('processes', before.get('j_processes') or []))
    validate_scope(db, workshop, codes, shared_workshops=extra.get('allowedWorkshops'), allow_shared=True)
    if before.get('c_tool_id'):
        allowed=extra.get('allowedWorkshops') if workshop=='全厂共享' else [workshop]
        pinned=db.execute(text('''select i.c_instance_code,r.c_workshop_code from t_mst_tooling_instance i
            left join t_res_base_resource r on r.c_resource_id=i.c_resource_code or r.c_resource_code=i.c_resource_code
            where i.c_tool_id=:id and nullif(i.c_resource_code,'') is not null'''), {'id':before['c_tool_id']}).mappings().all()
        if any(row['c_workshop_code'] not in allowed for row in pinned):
            raise HTTPException(422, detail={'code':'TOOL_INSTANCE_RESOURCE_MISMATCH','message':'已有实例绑定了其他车间设备，请先解除或调整实例的设备绑定'})
    payload['processes'] = codes
    return codes


def _instance_scope(db, master, payload, before=None):
    before = before or {}
    workshop = payload.get('workshop', before.get('c_workshop_code') or master['c_workshop_code'])
    if workshop != master['c_workshop_code']:
        raise HTTPException(422, detail={'code':'TOOL_INSTANCE_WORKSHOP_MISMATCH','message':'实例车间必须与工装主档一致'})
    bound = as_list(master.get('j_processes'))
    codes = resolve_process_codes(db, payload.get('processCodes', before.get('j_process_codes') or bound))
    if not codes or not set(codes).issubset(set(bound)):
        raise HTTPException(422, detail={'code':'TOOL_INSTANCE_PROCESS_MISMATCH','message':'实例必须指定主档已绑定的适用工序'})
    extra = _json(master.get('j_extra_data'), {})
    validate_scope(db, workshop, codes, shared_workshops=extra.get('allowedWorkshops'), allow_shared=True)
    resource = payload.get('resourceCode', before.get('c_resource_code'))
    if resource:
        row = db.execute(text('select c_workshop_code from t_res_base_resource where c_resource_id=:id or c_resource_code=:id'), {'id':resource}).mappings().first()
        allowed = extra.get('allowedWorkshops') if workshop == '全厂共享' else [workshop]
        if not row or row['c_workshop_code'] not in allowed:
            raise HTTPException(422, detail={'code':'TOOL_INSTANCE_RESOURCE_MISMATCH','message':'实例绑定设备与适用车间不一致'})
    return workshop, codes


def _sync_instance_scope(db, tool_id):
    db.execute(text("""update t_mst_tooling_instance i set c_workshop_code=r.c_workshop_code,
        j_process_codes=r.j_processes,d_update_time=now() from t_mst_tooling_resource r
        where i.c_tool_id=r.c_tool_id and r.c_tool_id=:id"""), {'id':tool_id})


@router.get('')
def list_tooling(db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows = db.execute(text('''select r.*, coalesce(i.instance_count,0) instance_count,
        coalesce(i.available_count,0) instance_available_count,
        coalesce(i.occupied_count,0) instance_occupied_count,
        coalesce(i.unavailable_count,0) instance_unavailable_count,
        coalesce(i.calibration_count,0) instance_calibration_count
        from t_mst_tooling_resource r
        left join (select c_tool_id,count(*) instance_count,
          count(*) filter(where c_tool_status in ('available','正常')) available_count,
          count(*) filter(where c_tool_status in ('occupied','actual','实际占用')) occupied_count,
          count(*) filter(where c_tool_status in ('repair','unavailable','不可用','维修')) unavailable_count,
          count(*) filter(where c_tool_status in ('calibration','待校准')) calibration_count
          from t_mst_tooling_instance group by c_tool_id) i on i.c_tool_id=r.c_tool_id
        where r.b_enabled=true order by r.c_tool_code''')).mappings().all()
    items=[]
    for row in rows:
        item=dict(row)
        bindings=db.execute(text('''select c_binding_id,c_tool_id,c_process_code,c_process_name,c_status,
            c_process_id,c_binding_status,c_source,d_source_update_time,d_create_time,d_update_time
            from t_mst_tooling_process_binding where c_tool_id=:id and coalesce(c_status,c_binding_status,'active')='active' order by c_process_code'''), {'id':item['c_tool_id']}).mappings().all()
        if bindings:
            item['processBindings']=[dict(binding) for binding in bindings]
            item['j_processes']=[binding['c_process_code'] for binding in bindings]
        else:
            item['processBindings']=[]
        items.append(item)
    return {'items': items}

@router.post('')
def create_tooling(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    tool_id = str(payload.get('id') or new_id('tool'))
    code = str(payload.get('code') or '').strip()
    name = str(payload.get('name') or '').strip()
    if not code or not name: raise HTTPException(422, detail={'code':'TOOL_REQUIRED','message':'工装编码和名称不能为空'})
    _tool_scope(db, payload)
    extra_data=dict(payload)
    if isinstance(payload.get('extra'), dict):
        extra_data.pop('extra', None)
        extra_data.update(payload['extra'])
    db.execute(text('''insert into t_mst_tooling_resource
      (c_tool_id,c_tool_code,c_tool_name,c_tool_type,c_specification,c_workshop_code,c_location,c_tool_status,n_total_quantity,n_available_quantity,n_changeover_minutes,j_processes,j_extra_data)
      values (:id,:code,:name,:type,:spec,:workshop,:location,:status,:total,:available,:changeover,cast(:processes as jsonb),cast(:extra as jsonb))'''), {
      'id':tool_id,'code':code,'name':name,'type':payload.get('type'),'spec':payload.get('spec'),'workshop':payload.get('workshop'),'location':payload.get('location'),'status':payload.get('status','available'),'total':payload.get('total',0),'available':payload.get('available',0),'changeover':payload.get('changeover',0),'processes':json.dumps(payload.get('processes',[]),ensure_ascii=False),'extra':json.dumps(extra_data,ensure_ascii=False,default=str)})
    # 按本次明确登记的数量建立唯一实例，数量型也必须由实体承担互斥。
    if int(float(payload.get('total') or 0)) > 0:
        total = int(float(payload['total']))
        for index in range(total):
            code_instance = f"{code}-{index + 1:03d}"
            db.execute(text('''insert into t_mst_tooling_instance
                (c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,c_workshop_code,c_specification,j_process_codes)
                values (:id,:tool,:code,'available',:workshop,:spec,cast(:processes as jsonb))
                on conflict (c_instance_code) do nothing'''), {'id': new_id('tool-inst'), 'tool': tool_id, 'code': code_instance, 'workshop': payload.get('workshop'), 'spec': payload.get('spec'), 'processes':json.dumps(payload['processes'])})
    if 'processes' in payload:
        for process_value in payload.get('processes') or []:
            process=_process_master(db, process_value)
            db.execute(text('''insert into t_mst_tooling_process_binding
                (c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,c_status,c_binding_status,c_source,c_created_by)
                values(:id,:tool,:process_id,:process_code,:process_name,'active','active','APS_MANUAL',:user)
                on conflict(c_tool_id,c_process_code) do update set c_process_id=excluded.c_process_id,c_process_name=excluded.c_process_name,c_status='active',c_binding_status='active' '''), {'id':new_id('tool-bind'),'tool':tool_id,'process_id':process['c_process_id'],'process_code':process['c_process_code'],'process_name':process['c_process_name'],'user':user['sub']})
    _audit(db, user, 'TOOLING_CREATE', tool_id, after={'code': code, 'name': name, 'mode': payload.get('mode'), 'total': payload.get('total', 0)})
    db.commit(); return {'id':tool_id,'status':'created'}

@router.put('/{tool_id}')
def update_tooling(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before = db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id': tool_id}).mappings().first()
    if not before: raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    scope_changed=any(k in payload for k in ('workshop','processes')) or 'allowedWorkshops' in (payload.get('extra') or {})
    if scope_changed:
        _tool_scope(db, payload, before)
    extra_data=dict(payload)
    if isinstance(payload.get('extra'), dict):
        extra_data.pop('extra', None)
        extra_data.update(payload['extra'])
    result = db.execute(text('''update t_mst_tooling_resource set c_tool_name=coalesce(:name,c_tool_name),c_tool_type=coalesce(:type,c_tool_type),c_specification=coalesce(:spec,c_specification),c_workshop_code=coalesce(:workshop,c_workshop_code),c_location=coalesce(:location,c_location),c_tool_status=coalesce(:status,c_tool_status),n_total_quantity=coalesce(:total,n_total_quantity),n_available_quantity=coalesce(:available,n_available_quantity),n_changeover_minutes=coalesce(:changeover,n_changeover_minutes),j_processes=coalesce(cast(:processes as jsonb),j_processes),j_extra_data=coalesce(j_extra_data,'{}'::jsonb) || cast(:extra as jsonb),d_update_time=now() where c_tool_id=:id'''), {'id':tool_id,'name':payload.get('name'),'type':payload.get('type'),'spec':payload.get('spec'),'workshop':payload.get('workshop'),'location':payload.get('location'),'status':payload.get('status'),'total':payload.get('total'),'available':payload.get('available'),'changeover':payload.get('changeover'),'processes':json.dumps(payload.get('processes')) if 'processes' in payload else None,'extra':json.dumps(extra_data,ensure_ascii=False,default=str)})
    if result.rowcount != 1: raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    if 'processes' in payload:
        db.execute(text("update t_mst_tooling_process_binding set c_status='disabled',c_binding_status='disabled',d_update_time=now() where c_tool_id=:tool"), {'tool':tool_id})
        for process_value in payload.get('processes') or []:
            process=_process_master(db, process_value)
            db.execute(text('''insert into t_mst_tooling_process_binding
                (c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,c_status,c_binding_status,c_source,c_created_by)
                values(:id,:tool,:process_id,:process_code,:process_name,'active','active','APS_MANUAL',:user)
                on conflict(c_tool_id,c_process_code) do update set c_process_id=excluded.c_process_id,c_process_name=excluded.c_process_name,c_status='active',c_binding_status='active' '''), {'id':new_id('tool-bind'),'tool':tool_id,'process_id':process['c_process_id'],'process_code':process['c_process_code'],'process_name':process['c_process_name'],'user':user['sub']})
    if scope_changed:
        _sync_instance_scope(db, tool_id)
    _audit(db, user, 'TOOLING_UPDATE', tool_id, before=dict(before), after=payload)
    db.commit(); return {'id':tool_id,'status':'updated'}

@router.delete('/{tool_id}')
def delete_tooling(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    result=db.execute(text('update t_mst_tooling_resource set b_enabled=false,d_update_time=now() where c_tool_id=:id'),{'id':tool_id})
    if result.rowcount != 1: raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    _audit(db, user, 'TOOLING_DISABLE', tool_id, after={'enabled': False})
    db.commit(); return {'id':tool_id,'status':'deleted'}

@router.get('/{tool_id}/instances')
def list_instances(tool_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    if not db.execute(text('select 1 from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id': tool_id}).scalar():
        raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    rows = db.execute(text('''select i.*, coalesce(i.c_resource_code,'') as current_resource,
        coalesce(t.c_task_id,'') as current_task_id, t.d_plan_start_time,t.d_plan_end_time
        from t_mst_tooling_instance i
        left join lateral (select c_task_id,d_plan_start_time,d_plan_end_time,c_resource_id
          from t_aps_task_schedule_task where c_resource_id=i.c_resource_code
            and c_task_status in ('planned','scheduled','dispatched')
          order by d_plan_start_time limit 1) t on true
        where i.c_tool_id=:id order by i.c_instance_code'''), {'id': tool_id}).mappings().all()
    return {'items':[dict(r) for r in rows]}

@router.post('/{tool_id}/instances')
def create_instance(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    resource = db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id': tool_id}).mappings().first()
    if not resource: raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    code = str(payload.get('instanceCode') or payload.get('code') or '').strip()
    if not code: raise HTTPException(422, detail={'code':'INSTANCE_CODE_REQUIRED','message':'工装实例编号不能为空'})
    workshop,codes=_instance_scope(db, resource, payload)
    iid = str(payload.get('instanceId') or new_id('tool-inst'))
    try:
        db.execute(text('''insert into t_mst_tooling_instance(c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,c_workshop_code,c_resource_code,j_product_ids,j_process_codes,c_specification,d_calibration_due_time)
          values(:id,:tool,:code,:status,:workshop,:resource,cast(:products as jsonb),cast(:processes as jsonb),:spec,:calibration)'''), {
            'id': iid, 'tool': tool_id, 'code': code, 'status': payload.get('status') or 'available',
            'workshop': workshop, 'resource': payload.get('resourceCode'),
            'products': json.dumps(payload.get('productIds') or []), 'processes': json.dumps(codes),
            'spec': payload.get('specification') or resource['c_specification'], 'calibration': payload.get('calibrationDueTime') or None})
    except Exception as exc:
        db.rollback(); raise HTTPException(409, detail={'code':'INSTANCE_DUPLICATE','message':str(exc)}) from exc
    _audit(db, user, 'TOOLING_INSTANCE_CREATE', iid, after=payload); db.commit(); return {'instanceId':iid,'status':'created'}

@router.put('/instances/{instance_id}')
def update_instance(instance_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before=db.execute(text('select * from t_mst_tooling_instance where c_tool_instance_id=:id'), {'id':instance_id}).mappings().first()
    if not before: raise HTTPException(404, detail={'code':'INSTANCE_NOT_FOUND','message':'工装实例不存在'})
    master=db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id'), {'id':before['c_tool_id']}).mappings().one()
    workshop,codes=_instance_scope(db, master, payload, before)
    payload={**payload, 'workshop':workshop, 'processCodes':codes}
    db.execute(text('''update t_mst_tooling_instance set c_tool_status=coalesce(:status,c_tool_status),c_workshop_code=coalesce(:workshop,c_workshop_code),c_resource_code=coalesce(:resource,c_resource_code),j_product_ids=coalesce(cast(:products as jsonb),j_product_ids),j_process_codes=coalesce(cast(:processes as jsonb),j_process_codes),c_specification=coalesce(:spec,c_specification),d_calibration_due_time=coalesce(:calibration,d_calibration_due_time),d_update_time=now() where c_tool_instance_id=:id'''), {'id':instance_id,'status':payload.get('status'),'workshop':payload.get('workshop'),'resource':payload.get('resourceCode'),'products':json.dumps(payload['productIds']) if 'productIds' in payload else None,'processes':json.dumps(payload['processCodes']) if 'processCodes' in payload else None,'spec':payload.get('specification'),'calibration':payload.get('calibrationDueTime')})
    _audit(db,user,'TOOLING_INSTANCE_UPDATE',instance_id,before=dict(before),after=payload); db.commit(); return {'instanceId':instance_id,'status':'updated'}

@router.get('/{tool_id}/bindings')
def list_bindings(tool_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,c_status,c_binding_status,c_source,d_source_update_time,d_create_time,d_update_time
        from t_mst_tooling_process_binding where c_tool_id=:id and coalesce(c_status,c_binding_status,'active')='active' order by c_process_code'''), {'id':tool_id}).mappings().all()
    if not rows:
        legacy=db.execute(text('select j_processes from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id':tool_id}).scalar()
        rows=[{'c_binding_id':f'legacy-{tool_id}-{i}','c_tool_id':tool_id,'c_process_code':str(p),'c_process_name':str(p),'c_status':'active'} for i,p in enumerate(_json(legacy,[])) if p and p != '未绑定标准工序']
    return {'items':[dict(r) for r in rows]}

@router.post('/{tool_id}/bindings')
def create_binding(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    process=str(payload.get('processCode') or payload.get('process') or '').strip()
    if not process: raise HTTPException(422,detail={'code':'PROCESS_REQUIRED','message':'适用工序不能为空'})
    if not db.execute(text('select 1 from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id':tool_id}).scalar(): raise HTTPException(404,detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    master=_process_master(db, process)
    tool=db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id'), {'id':tool_id}).mappings().one()
    scope={'processes':list(dict.fromkeys([*as_list(tool['j_processes']),master['c_process_code']]))}
    _tool_scope(db,scope,tool)
    bid=str(payload.get('bindingId') or new_id('tool-bind'))
    try: db.execute(text('''insert into t_mst_tooling_process_binding(c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,c_status,c_binding_status,c_source,d_source_update_time,c_created_by) values(:id,:tool,:process_id,:code,:name,'active','active',:source,:source_time,:user) on conflict(c_tool_id,c_process_code) do update set c_status='active',c_binding_status='active',d_update_time=now()'''), {'id':bid,'tool':tool_id,'process_id':master['c_process_id'],'code':master['c_process_code'],'name':master['c_process_name'],'source':payload.get('source') or 'APS_MANUAL','source_time':payload.get('sourceUpdateTime'),'user':user['sub']})
    except Exception as exc: db.rollback(); raise HTTPException(409,detail={'code':'BINDING_DUPLICATE','message':'该工装已绑定此工序'}) from exc
    db.execute(text('update t_mst_tooling_resource set j_processes=cast(:codes as jsonb),d_update_time=now() where c_tool_id=:id'), {'id':tool_id,'codes':json.dumps(scope['processes'])})
    _sync_instance_scope(db, tool_id)
    _audit(db,user,'TOOLING_BINDING_CREATE',bid,after={'toolId':tool_id,'processCode':process}); db.commit(); return {'bindingId':bid,'status':'created'}

@router.delete('/bindings/{binding_id}')
def delete_binding(binding_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    row=db.execute(text('select * from t_mst_tooling_process_binding where c_binding_id=:id'), {'id':binding_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'BINDING_NOT_FOUND','message':'工序绑定不存在'})
    db.execute(text("update t_mst_tooling_process_binding set c_status='disabled',c_binding_status='disabled',d_update_time=now() where c_binding_id=:id"), {'id':binding_id})
    db.execute(text("""update t_mst_tooling_resource r set j_processes=coalesce((select jsonb_agg(c_process_code)
        from t_mst_tooling_process_binding where c_tool_id=:id and c_status='active'),'[]'::jsonb),d_update_time=now()
        where r.c_tool_id=:id"""), {'id':row['c_tool_id']})
    _sync_instance_scope(db, row['c_tool_id'])
    _audit(db,user,'TOOLING_BINDING_DELETE',binding_id,before=dict(row)); db.commit()
    return {'bindingId':binding_id,'status':'deleted'}

@router.get('/{tool_id}/unavailability')
def list_unavailability(tool_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text("select * from t_mst_tooling_unavailability where c_tool_id=:id and c_status='active' order by d_start_time"), {'id':tool_id}).mappings().all(); return {'items':[dict(r) for r in rows]}

@router.post('/{tool_id}/unavailability')
def create_unavailability(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    start=payload.get('startTime') or payload.get('start'); end=payload.get('endTime') or payload.get('end')
    if not start or not end: raise HTTPException(422,detail={'code':'UNAVAILABLE_TIME_REQUIRED','message':'不可用开始和结束时间不能为空'})
    uid=str(payload.get('unavailableId') or new_id('tool-unavailable'))
    try:
        db.execute(text('''insert into t_mst_tooling_unavailability(c_unavailable_id,c_tool_id,c_tool_instance_id,d_start_time,d_end_time,c_reason,c_created_by) values(:id,:tool,:instance,:start,:end,:reason,:user)'''), {'id':uid,'tool':tool_id,'instance':payload.get('instanceId'),'start':start,'end':end,'reason':payload.get('reason'),'user':user['sub']})
    except Exception as exc: db.rollback(); raise HTTPException(422,detail={'code':'UNAVAILABLE_TIME_INVALID','message':str(exc)}) from exc
    _audit(db,user,'TOOLING_UNAVAILABILITY_CREATE',uid,after=payload); db.commit(); return {'unavailableId':uid,'status':'created'}

@router.delete('/unavailability/{unavailable_id}')
def delete_unavailability(unavailable_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    row=db.execute(text('select * from t_mst_tooling_unavailability where c_unavailable_id=:id'), {'id':unavailable_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'UNAVAILABLE_NOT_FOUND','message':'不可用时段不存在'})
    db.execute(text("update t_mst_tooling_unavailability set c_status='disabled',d_update_time=now() where c_unavailable_id=:id"), {'id':unavailable_id}); _audit(db,user,'TOOLING_UNAVAILABILITY_DELETE',unavailable_id,before=dict(row)); db.commit(); return {'unavailableId':unavailable_id,'status':'deleted'}

@router.get('/{tool_id}/occupancy')
def list_occupancy(tool_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select t.c_task_id,t.c_schedule_version_id,t.c_order_id,t.c_order_process_id,t.c_resource_id,t.d_plan_start_time,t.d_plan_end_time,t.n_plan_quantity,t.c_task_status
        from t_aps_task_schedule_task t where t.c_resource_id=:id or t.c_resource_id=(select c_tool_code from t_mst_tooling_resource where c_tool_id=:id)
        order by t.d_plan_start_time'''), {'id':tool_id}).mappings().all()
    return {'items':[dict(r) for r in rows]}

@router.get('/{tool_id}/changes')
def list_changes(tool_id: str, db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('''select c_log_id,c_operator_id,c_action_code,c_business_id,j_before_data,j_after_data,c_result_status,d_create_time
        from t_aud_log_operation_log where c_business_type='tooling' and (c_business_id=:id or j_after_data->>'toolId'=:id) order by d_create_time desc limit 100'''), {'id':tool_id}).mappings().all()
    return {'items':[dict(r) for r in rows]}

@router.get('/joint-plans')
def list_joint_plans(db: Session = Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text("select c_joint_plan_id,c_joint_plan_code,c_joint_plan_name,j_plan_data from t_mst_tooling_joint_plan where b_enabled=true order by c_joint_plan_code")).mappings().all()
    return {'items':[{'id':r['c_joint_plan_id'],'code':r['c_joint_plan_code'],'name':r['c_joint_plan_name'],**(r['j_plan_data'] or {})} for r in rows]}

@router.post('/joint-plans')
def create_joint_plan(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    code=str(payload.get('code') or '').strip(); name=str(payload.get('name') or '').strip()
    if not code or not name: raise HTTPException(422,detail={'code':'JOINT_PLAN_REQUIRED','message':'联产方案编码和名称不能为空'})
    pid=str(payload.get('id') or new_id('joint'))
    db.execute(text("insert into t_mst_tooling_joint_plan(c_joint_plan_id,c_joint_plan_code,c_joint_plan_name,j_plan_data,c_created_by) values (:id,:code,:name,cast(:data as jsonb),:user)"),{'id':pid,'code':code,'name':name,'data':json.dumps(payload,ensure_ascii=False,default=str),'user':user['sub']})
    db.commit(); return {'id':pid,'code':code,'status':'created'}
