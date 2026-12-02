import json
from collections import defaultdict
from zoneinfo import ZoneInfo
from datetime import datetime
from math import isfinite
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from app.scheduling.tooling_outages import tooling_outage_impacts
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.adoption_baseline import lock_adoption_state, lock_plan_writer
from app.services.ids import new_id
from app.services.tooling_audit import change_summary, record_tool_change, resolve_tool_ids
from app.services.workshop_binding import validate_scope, resolve_process_codes, as_list

router = APIRouter(prefix='/aps/tooling', tags=['tooling'])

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


def _tool_extra(payload):
    extra_data = {key: value for key, value in payload.items() if key != 'extra'}
    extra = payload.get('extra')
    if isinstance(extra, dict):
        extra_data.update(extra)
    if 'participatesInAps' in extra_data and not isinstance(extra_data['participatesInAps'], bool):
        raise HTTPException(422, detail={'code':'TOOL_APS_PARTICIPATION_INVALID','message':'是否参与 APS 排产必须为是或否'})
    if payload.get('changeover') is not None:
        try:
            minutes = float(payload['changeover'])
        except (ValueError, TypeError, OverflowError):
            minutes = -1
        if not isfinite(minutes) or minutes < 0:
            raise HTTPException(422, detail={'code':'TOOL_CHANGEOVER_INVALID','message':'工装切换时间必须为非负分钟数'})
    return extra_data


# An assignment is one physical instance in a saved task, including setup time.
# Capability bindings alone cannot identify which tool a plan reserved.
_FUTURE_TOOL_ASSIGNMENTS = """
    from t_aps_task_schedule_task t
    join t_aps_version_schedule_version v using(c_schedule_version_id)
    cross join lateral (
        select distinct value from jsonb_array_elements_text(
            case when jsonb_typeof(t.j_schedule_details->'toolInstanceIds')='array'
                 then t.j_schedule_details->'toolInstanceIds' else '[]'::jsonb end)
    ) assigned
    join t_mst_tooling_instance i on i.c_tool_instance_id=assigned.value
"""
_OPEN_TOOL_TASK = """t.d_plan_end_time>now() and t.d_plan_start_time is not null
    and t.c_task_status not in ('completed','cancelled')
    and (t.j_schedule_details->>'processingMode') is distinct from 'outsource'"""


@router.get('')
def list_tooling(db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')),
                 include_planned_counts: bool = False, include_details: bool = False):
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
    planned_counts = {}
    if include_planned_counts:
        planned_counts = dict(db.execute(text(f"""select i.c_tool_id,count(*) {_FUTURE_TOOL_ASSIGNMENTS}
            where {_OPEN_TOOL_TASK} and v.c_schedule_status='formal' group by i.c_tool_id""")).all())
    tool_ids = [row['c_tool_id'] for row in rows]
    bindings_by_tool = _active_tool_bindings(db, tool_ids)
    instances_by_tool, outages_by_tool = defaultdict(list), defaultdict(list)
    if include_details and tool_ids:
        for instance in _tool_instance_rows(db, tool_ids):
            instances_by_tool[instance['c_tool_id']].append(instance)
        for period in db.execute(text("""select * from t_mst_tooling_unavailability
            where c_tool_id=any(:ids) and c_status='active' order by d_start_time"""),
            {'ids': tool_ids}).mappings():
            outages_by_tool[period['c_tool_id']].append(dict(period))
    items=[]
    for row in rows:
        item = dict(row)
        tool_id = item['c_tool_id']
        if include_planned_counts:
            item['planned_count'] = planned_counts.get(tool_id, 0)
        bindings = bindings_by_tool.get(tool_id, [])
        if bindings:
            item['j_processes'] = [binding['c_process_code'] for binding in bindings]
        item['processBindings'] = bindings
        if include_details:
            if not bindings:
                item['processBindings'] = _legacy_tool_bindings(tool_id, item['j_processes'])
            item['instances'] = instances_by_tool[tool_id]
            item['unavailability'] = outages_by_tool[tool_id]
        items.append(item)
    return {'items': items}

@router.post('', dependencies=[Depends(lock_plan_writer)])
def create_tooling(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    tool_id = str(payload.get('id') or new_id('tool'))
    code = str(payload.get('code') or '').strip()
    name = str(payload.get('name') or '').strip()
    if not code or not name: raise HTTPException(422, detail={'code':'TOOL_REQUIRED','message':'工装编码和名称不能为空'})
    _tool_scope(db, payload)
    extra_data = _tool_extra(payload)
    created = db.execute(text('''insert into t_mst_tooling_resource
      (c_tool_id,c_tool_code,c_tool_name,c_tool_type,c_specification,c_workshop_code,c_location,c_tool_status,n_total_quantity,n_available_quantity,n_changeover_minutes,j_processes,j_extra_data)
      values (:id,:code,:name,:type,:spec,:workshop,:location,:status,:total,:available,:changeover,cast(:processes as jsonb),cast(:extra as jsonb)) returning *'''), {
      'id':tool_id,'code':code,'name':name,'type':payload.get('type'),'spec':payload.get('spec'),'workshop':payload.get('workshop'),'location':payload.get('location'),'status':payload.get('status','available'),'total':payload.get('total',0),'available':payload.get('available',0),'changeover':payload.get('changeover',0),'processes':json.dumps(payload.get('processes',[]),ensure_ascii=False),'extra':json.dumps(extra_data,ensure_ascii=False,default=str)}).mappings().one()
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
    record_tool_change(db, user, 'TOOLING_CREATE', tool_id, after=created)
    db.commit(); return {'id':tool_id,'status':'created'}

@router.put('/{tool_id}', dependencies=[Depends(lock_plan_writer)])
def update_tooling(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before = db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true for update'), {'id': tool_id}).mappings().first()
    if not before: raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    scope_changed=any(k in payload for k in ('workshop','processes')) or 'allowedWorkshops' in (payload.get('extra') or {})
    if scope_changed:
        _tool_scope(db, payload, before)
    extra_data = _tool_extra(payload)
    result = db.execute(text('''update t_mst_tooling_resource set c_tool_name=coalesce(:name,c_tool_name),c_tool_type=coalesce(:type,c_tool_type),c_specification=coalesce(:spec,c_specification),c_workshop_code=coalesce(:workshop,c_workshop_code),c_location=coalesce(:location,c_location),c_tool_status=coalesce(:status,c_tool_status),n_total_quantity=coalesce(:total,n_total_quantity),n_available_quantity=coalesce(:available,n_available_quantity),n_changeover_minutes=coalesce(:changeover,n_changeover_minutes),j_processes=coalesce(cast(:processes as jsonb),j_processes),j_extra_data=coalesce(j_extra_data,'{}'::jsonb) || cast(:extra as jsonb),d_update_time=now() where c_tool_id=:id returning *'''), {'id':tool_id,'name':payload.get('name'),'type':payload.get('type'),'spec':payload.get('spec'),'workshop':payload.get('workshop'),'location':payload.get('location'),'status':payload.get('status'),'total':payload.get('total'),'available':payload.get('available'),'changeover':payload.get('changeover'),'processes':json.dumps(payload.get('processes')) if 'processes' in payload else None,'extra':json.dumps(extra_data,ensure_ascii=False,default=str)})
    saved = result.mappings().one()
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
    record_tool_change(db, user, 'TOOLING_UPDATE', tool_id, before=before, after=saved)
    db.commit(); return {'id':tool_id,'status':'updated'}

@router.delete('/{tool_id}', dependencies=[Depends(lock_plan_writer)])
def delete_tooling(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    result=db.execute(text('update t_mst_tooling_resource set b_enabled=false,d_update_time=now() where c_tool_id=:id and b_enabled'),{'id':tool_id})
    if result.rowcount:
        record_tool_change(db, user, 'TOOLING_DISABLE', tool_id, after={'enabled': False})
    elif not db.execute(text('select 1 from t_mst_tooling_resource where c_tool_id=:id'), {'id':tool_id}).scalar():
        raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    db.commit(); return {'id':tool_id,'status':'deleted'}

def _tool_instance_rows(db, tool_ids):
    rows = db.execute(text('''select i.*, coalesce(t.c_resource_code,i.c_resource_code,'') as current_resource,
        coalesce(t.c_task_id,'') as current_task_id, t.d_plan_start_time,t.d_plan_end_time
        from t_mst_tooling_instance i
        left join lateral (select a.c_task_id,a.d_plan_start_time,a.d_plan_end_time,coalesce(r.c_resource_code,a.c_resource_id) as c_resource_code
          from t_aps_task_schedule_task a
          join t_aps_version_schedule_version v on v.c_schedule_version_id=a.c_schedule_version_id and v.c_schedule_status='formal'
          left join t_res_base_resource r on r.c_resource_id=a.c_resource_id
          where jsonb_exists(a.j_schedule_details->'toolInstanceIds',i.c_tool_instance_id)
            and a.c_task_status not in ('completed','cancelled') and a.d_plan_start_time<=now() and a.d_plan_end_time>now()
          order by a.d_plan_start_time limit 1) t on true
        where i.c_tool_id=any(:ids) order by i.c_tool_id,i.c_instance_code'''), {'ids': tool_ids}).mappings()
    return [dict(row) for row in rows]

@router.get('/{tool_id}/instances')
def list_instances(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    if not db.execute(text('select 1 from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id': tool_id}).scalar():
        raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    return {'items': _tool_instance_rows(db, [tool_id])}

@router.post('/{tool_id}/instances', dependencies=[Depends(lock_plan_writer)])
def create_instance(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    resource = db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'), {'id': tool_id}).mappings().first()
    if not resource: raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    code = str(payload.get('instanceCode') or payload.get('code') or '').strip()
    if not code: raise HTTPException(422, detail={'code':'INSTANCE_CODE_REQUIRED','message':'工装实例编号不能为空'})
    workshop,codes=_instance_scope(db, resource, payload)
    iid = str(payload.get('instanceId') or new_id('tool-inst'))
    try:
        saved = db.execute(text('''insert into t_mst_tooling_instance(c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,c_workshop_code,c_resource_code,j_product_ids,j_process_codes,c_specification,d_calibration_due_time)
          values(:id,:tool,:code,:status,:workshop,:resource,cast(:products as jsonb),cast(:processes as jsonb),:spec,:calibration) returning *'''), {
            'id': iid, 'tool': tool_id, 'code': code, 'status': payload.get('status') or 'available',
            'workshop': workshop, 'resource': payload.get('resourceCode'),
            'products': json.dumps(payload.get('productIds') or []), 'processes': json.dumps(codes),
            'spec': payload.get('specification') or resource['c_specification'], 'calibration': payload.get('calibrationDueTime') or None}).mappings().one()
    except Exception as exc:
        db.rollback(); raise HTTPException(409, detail={'code':'INSTANCE_DUPLICATE','message':str(exc)}) from exc
    record_tool_change(db, user, 'TOOLING_INSTANCE_CREATE', tool_id, after=saved); db.commit(); return {'instanceId':iid,'status':'created'}

@router.put('/instances/{instance_id}', dependencies=[Depends(lock_plan_writer)])
def update_instance(instance_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    before=db.execute(text('select * from t_mst_tooling_instance where c_tool_instance_id=:id for update'), {'id':instance_id}).mappings().first()
    if not before: raise HTTPException(404, detail={'code':'INSTANCE_NOT_FOUND','message':'工装实例不存在'})
    master=db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id'), {'id':before['c_tool_id']}).mappings().one()
    workshop,codes=_instance_scope(db, master, payload, before)
    saved = db.execute(text("""
        update t_mst_tooling_instance set c_tool_status=coalesce(:status,c_tool_status),
            c_workshop_code=:workshop,
            c_resource_code=case when :set_resource then :resource else c_resource_code end,
            j_product_ids=coalesce(cast(:products as jsonb),j_product_ids),
            j_process_codes=cast(:processes as jsonb),c_specification=coalesce(:spec,c_specification),
            d_calibration_due_time=case when :set_calibration then cast(:calibration as timestamptz) else d_calibration_due_time end,
            d_update_time=now()
        where c_tool_instance_id=:id returning *
    """), {
        'id': instance_id, 'status': payload.get('status'), 'workshop': workshop,
        'resource': payload.get('resourceCode'), 'set_resource': 'resourceCode' in payload,
        'products': json.dumps(payload['productIds']) if 'productIds' in payload else None,
        'processes': json.dumps(codes), 'spec': payload.get('specification'),
        'calibration': payload.get('calibrationDueTime'), 'set_calibration': 'calibrationDueTime' in payload,
    }).mappings().one()
    record_tool_change(db,user,'TOOLING_INSTANCE_UPDATE',before['c_tool_id'],before=before,after=saved); db.commit(); return {'instanceId':instance_id,'status':'updated'}

def _active_tool_bindings(db, tool_ids):
    bindings = defaultdict(list)
    if tool_ids:
        rows = db.execute(text("""select c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,c_status,
            c_binding_status,c_source,d_source_update_time,d_create_time,d_update_time
            from t_mst_tooling_process_binding where c_tool_id=any(:ids)
            and coalesce(c_status,c_binding_status,'active')='active' order by c_tool_id,c_process_code"""),
            {'ids': tool_ids}).mappings()
        for row in rows:
            bindings[row['c_tool_id']].append(dict(row))
    return bindings


def _legacy_tool_bindings(tool_id, values):
    return [{'c_binding_id': f'legacy-{tool_id}-{i}', 'c_tool_id': tool_id, 'c_process_code': str(code),
             'c_process_name': str(code), 'c_status': 'active', 'legacy': True}
            for i, code in enumerate(_json(values,[])) if code and code != '未绑定标准工序']


def _tool_bindings(db, tool_id):
    bindings = _active_tool_bindings(db, [tool_id]).get(tool_id)
    if bindings:
        return bindings
    legacy = db.execute(text('select j_processes from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true'),
                        {'id': tool_id}).scalar()
    return _legacy_tool_bindings(tool_id, legacy)


@router.get('/{tool_id}/bindings')
def list_bindings(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    return {'items':_tool_bindings(db,tool_id)}

def _activate_binding(db, tool_id, master, user, payload):
    try:
        return db.execute(text("""insert into t_mst_tooling_process_binding
            (c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,c_status,c_binding_status,c_source,d_source_update_time,c_created_by)
            values (:id,:tool,:process_id,:code,:name,'active','active',:source,:source_time,:user)
            on conflict(c_tool_id,c_process_code) do update set c_process_id=excluded.c_process_id,
                c_process_name=excluded.c_process_name,c_status='active',c_binding_status='active',d_update_time=now()
            returning c_binding_id"""), {
                'id':payload.get('bindingId') or new_id('tool-bind'), 'tool':tool_id,
                'process_id':master['c_process_id'], 'code':master['c_process_code'], 'name':master['c_process_name'],
                'source':payload.get('source') or 'APS_MANUAL', 'source_time':payload.get('sourceUpdateTime'), 'user':user['sub'],
            }).scalar_one()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409,detail={'code':'BINDING_DUPLICATE','message':'绑定编号已被使用，请刷新后重试'}) from exc


def _save_binding(db, user, tool_id, payload, binding_id=None):
    process=str(payload.get('processCode') or payload.get('process') or '').strip()
    if not process:
        raise HTTPException(422,detail={'code':'PROCESS_REQUIRED','message':'请选择适用工序'})
    tool=db.execute(text('select * from t_mst_tooling_resource where c_tool_id=:id and b_enabled=true for update'),
                    {'id':tool_id}).mappings().first()
    if not tool:
        raise HTTPException(404,detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    bindings=_tool_bindings(db,tool_id)
    old=next((row for row in bindings if row['c_binding_id']==binding_id),None)
    if binding_id is not None and (not old or payload.get('previousProcessCode',old['c_process_code'])!=old['c_process_code']):
        raise HTTPException(409,detail={'code':'BINDING_CHANGED','message':'该绑定已变更，请刷新后再修改'})

    master=_process_master(db,process)
    code=master['c_process_code']
    others=[row for row in bindings if row is not old]
    if old and any(row['c_process_code']==code for row in others):
        raise HTTPException(409,detail={'code':'BINDING_DUPLICATE','message':'该工装已绑定此工序'})
    codes=_tool_scope(db,{'processes':[row['c_process_code'] for row in others]+[code]},tool)
    # Older tools may only have j_processes. Materialize their other bindings
    # together with this write so they stay visible once real binding rows exist.
    for row in others:
        if row.get('legacy') and row['c_process_code']!=code:
            _activate_binding(db,tool_id,_process_master(db,row['c_process_code']),user,{})
    if old and old['c_process_code']!=code:
        db.execute(text("""update t_mst_tooling_process_binding set c_status='disabled',
            c_binding_status='disabled',d_update_time=now() where c_tool_id=:tool and c_binding_id=:id"""),
            {'tool':tool_id,'id':binding_id})
    actual_id=_activate_binding(db,tool_id,master,user,payload)
    db.execute(text('update t_mst_tooling_resource set j_processes=cast(:codes as jsonb),d_update_time=now() where c_tool_id=:tool'),
               {'tool':tool_id,'codes':json.dumps(codes)})
    _sync_instance_scope(db,tool_id)
    saved=_tool_bindings(db,tool_id)
    if not any(row['c_process_code'] == code for row in bindings) or (old and old['c_process_code'] != code):
        record_tool_change(db,user,'TOOLING_BINDING_UPDATE' if old else 'TOOLING_BINDING_CREATE',tool_id,
                           before=old,after=next(row for row in saved if row['c_binding_id']==actual_id))
    db.commit()
    return {'bindingId':actual_id,'status':'updated' if old else 'created','items':saved}


@router.post('/{tool_id}/bindings', dependencies=[Depends(lock_plan_writer)])
def create_binding(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    return _save_binding(db,user,tool_id,payload)


@router.put('/{tool_id}/bindings/{binding_id}', dependencies=[Depends(lock_plan_writer)])
def update_binding(tool_id: str, binding_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    return _save_binding(db,user,tool_id,payload,binding_id)


@router.delete('/bindings/{binding_id}', dependencies=[Depends(lock_plan_writer)])
def delete_binding(binding_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    row=db.execute(text('''select b.* from t_mst_tooling_process_binding b join t_mst_tooling_resource t using (c_tool_id)
        where b.c_binding_id=:id for update of t,b'''), {'id':binding_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'BINDING_NOT_FOUND','message':'工序绑定不存在'})
    if (row['c_status'] or row['c_binding_status']) == 'disabled':
        return {'bindingId':binding_id,'status':'deleted'}
    db.execute(text("update t_mst_tooling_process_binding set c_status='disabled',c_binding_status='disabled',d_update_time=now() where c_binding_id=:id"), {'id':binding_id})
    db.execute(text("""update t_mst_tooling_resource r set j_processes=coalesce((select jsonb_agg(c_process_code)
        from t_mst_tooling_process_binding where c_tool_id=:id and c_status='active'),'[]'::jsonb),d_update_time=now()
        where r.c_tool_id=:id"""), {'id':row['c_tool_id']})
    _sync_instance_scope(db, row['c_tool_id'])
    record_tool_change(db,user,'TOOLING_BINDING_DELETE',row['c_tool_id'],before=row); db.commit()
    return {'bindingId':binding_id,'status':'deleted'}

def _outage_window(db, tool_id, payload):
    try:
        times = []
        for key in ('start', 'end'):
            value = payload.get(key + 'Time') or payload.get(key)
            instant = datetime.fromisoformat(str(value).replace('Z','+00:00'))
            times.append(instant if instant.tzinfo else instant.replace(tzinfo=ZoneInfo('Asia/Shanghai')))
    except (TypeError, ValueError):
        raise HTTPException(422, detail={'code':'UNAVAILABLE_TIME_INVALID','message':'请填写有效的开始和结束时间'})
    if times[1] <= times[0]:
        raise HTTPException(422, detail={'code':'UNAVAILABLE_TIME_INVALID','message':'结束时间必须晚于开始时间'})
    if not db.execute(text('select 1 from t_mst_tooling_resource where c_tool_id=:tool and b_enabled'),
                      {'tool':tool_id}).scalar():
        raise HTTPException(404, detail={'code':'TOOL_NOT_FOUND','message':'工装不存在'})
    instance = payload.get('instanceId') or None
    instance_code = db.execute(text('select c_instance_code from t_mst_tooling_instance where c_tool_id=:tool and c_tool_instance_id=:instance'),
                               {'tool':tool_id,'instance':instance}).scalar() if instance else None
    if instance and not instance_code:
        raise HTTPException(422, detail={'code':'TOOL_INSTANCE_INVALID','message':'所选实例不属于此工装'})
    return {'start':times[0],'end':times[1],'instance':instance,'instanceCode':instance_code}


@router.get('/{tool_id}/unavailability')
def list_unavailability(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')), include_impacts: bool = True):
    rows = db.execute(text("select * from t_mst_tooling_unavailability where c_tool_id=:id and c_status='active' order by d_start_time"),
                      {'id':tool_id}).mappings().all()
    if not include_impacts:
        return {'items':[dict(r) for r in rows]}
    impacts = defaultdict(list)
    if rows:
        for item in tooling_outage_impacts(db, tool_id=tool_id):
            impacts[item['unavailableId']].append(item)
    return {'items':[{**r, 'affectedTasks':impacts[r['c_unavailable_id']]} for r in rows]}


@router.post('/{tool_id}/unavailability/preview')
def preview_unavailability(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    window = _outage_window(db, tool_id, payload)
    return {'affectedTasks':tooling_outage_impacts(db, tool_id=tool_id, proposed=window)}


@router.post('/{tool_id}/unavailability')
def create_unavailability(tool_id: str, payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    # Serialize a sudden outage with adoption, dispatch and plan generation.
    lock_adoption_state(db)
    window = _outage_window(db, tool_id, payload)
    uid = str(payload.get('unavailableId') or new_id('tool-unavailable'))
    reason = str(payload.get('reason') or '').strip()
    if len(reason)>500:
        raise HTTPException(422, detail={'code':'UNAVAILABLE_REASON_INVALID','message':'原因不能超过 500 个字符'})
    if len(uid)>64 or db.execute(text('select 1 from t_mst_tooling_unavailability where c_unavailable_id=:id'), {'id':uid}).scalar():
        raise HTTPException(409, detail={'code':'UNAVAILABLE_ID_CONFLICT','message':'不可用时段编号无效或已存在，请刷新后重试'})
    row = db.execute(text("""insert into t_mst_tooling_unavailability
        (c_unavailable_id,c_tool_id,c_tool_instance_id,d_start_time,d_end_time,c_reason,c_created_by)
        values(:id,:tool,:instance,:start,:end,:reason,:user) returning *"""),
        {**window, 'tool':tool_id,'id':uid,'reason':reason,'user':user['sub']}).mappings().one()
    impacts = tooling_outage_impacts(db, tool_id=tool_id, proposed=window)
    for item in impacts:
        item['unavailableId'] = uid
    record_tool_change(db,user,'TOOLING_UNAVAILABILITY_CREATE',tool_id,after={**row,'instanceCode':window['instanceCode']})
    db.commit()
    return {'unavailableId':uid,'status':'created','item':{**row,'affectedTasks':impacts}}


@router.delete('/unavailability/{unavailable_id}', dependencies=[Depends(lock_plan_writer)])
def delete_unavailability(unavailable_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    row=db.execute(text("""select u.*,i.c_instance_code as "instanceCode" from t_mst_tooling_unavailability u
        left join t_mst_tooling_instance i using(c_tool_id,c_tool_instance_id)
        where u.c_unavailable_id=:id for update of u"""), {'id':unavailable_id}).mappings().first()
    if not row:
        raise HTTPException(404,detail={'code':'UNAVAILABLE_NOT_FOUND','message':'不可用时段不存在'})
    if row['c_status'] == 'disabled':
        return {'unavailableId':unavailable_id,'status':'deleted'}
    db.execute(text("update t_mst_tooling_unavailability set c_status='disabled',d_update_time=now() where c_unavailable_id=:id"), {'id':unavailable_id})
    record_tool_change(db,user,'TOOLING_UNAVAILABILITY_DELETE',row['c_tool_id'],before=row)
    db.commit()
    return {'unavailableId':unavailable_id,'status':'deleted'}

@router.get('/{tool_id}/occupancy')
def list_occupancy(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')),
                   include_preplans: bool = False):
    statuses = ['formal', 'candidate'] if include_preplans else ['formal']
    rows = db.execute(text(f"""select t.c_task_id,t.c_schedule_version_id,v.c_schedule_version_no,v.c_schedule_status,
        t.c_order_id,o.c_order_no,case when lines.line_count>1 then
            coalesce(nullif(o.c_order_line_no,''),lines.line_index::text) end as order_display_line,
        t.c_order_process_id,p.c_process_name,p.c_process_code,
        t.c_resource_id,r.c_resource_code,i.c_tool_instance_id,i.c_instance_code,
        t.d_plan_start_time,t.d_plan_end_time,t.n_plan_quantity,t.c_task_status,t.b_frozen,
        t.j_schedule_details->>'setupStart' as setup_start
        {_FUTURE_TOOL_ASSIGNMENTS}
        left join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        left join lateral (
            select count(*) as line_count,count(*) filter(where s.c_order_id<=o.c_order_id) as line_index
            from t_ord_base_production_order s where s.c_order_no=o.c_order_no
                and not s.b_source_excluded and s.c_order_status<>'source_excluded'
        ) lines on true
        left join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join t_res_base_resource r on r.c_resource_id=t.c_resource_id
        where {_OPEN_TOOL_TASK} and i.c_tool_id=:id and v.c_schedule_status=any(:statuses)
        order by t.d_plan_start_time,v.c_schedule_version_no,t.c_task_id,i.c_instance_code"""),
        {'id':tool_id, 'statuses':statuses}).mappings()
    items = []
    for row in rows:
        item = dict(row)
        start = item['d_plan_start_time']
        setup = item.pop('setup_start')
        if setup:
            try:
                setup_time = datetime.fromisoformat(setup.replace('Z', '+00:00'))
                start = min(start, setup_time) if setup_time.tzinfo else start
            except ValueError:
                pass  # Legacy plans can have an empty or invalid setup timestamp.
        item['d_occupied_start_time'] = start
        items.append(item)
    items.sort(key=lambda item: item['d_occupied_start_time'])
    return {'items':items}


@router.get('/{tool_id}/changes')
def list_changes(tool_id: str, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read')),
                 limit: int = Query(100, ge=1, le=100), cursor: str | None = None, include_snapshots: bool = True):
    params = {'id': tool_id, 'limit': limit + 1}
    boundary = ''
    if cursor:
        try:
            timestamp, seq = cursor.rsplit('|', 1)
            params.update(at=datetime.fromisoformat(timestamp), seq=int(seq))
            if not params['at'].tzinfo or not 0 <= params['seq'] < 2**63:
                raise ValueError
        except (ValueError, OverflowError):
            raise HTTPException(422, detail={'message':'变更记录分页位置无效'})
        boundary = 'where (h.d_create_time,h.n_record_seq)<(:at,:seq)'
    # Historical child records used their own ID. Prefer their recorded parent,
    # then resolve legacy instance IDs that were logged without any parent key.
    rows = db.execute(text(f"""with history as (
        select a.n_record_seq,a.c_log_id,a.c_operator_id,a.c_action_code,a.c_business_id,
            a.j_before_data,a.j_after_data,a.c_result_status,a.d_create_time
        from t_aud_log_operation_log a
        where a.c_business_type='tooling' and (
            case when a.c_action_code in ('TOOLING_CREATE','TOOLING_UPDATE','TOOLING_DISABLE')
                then a.c_business_id
                else coalesce(a.j_after_data->>'toolId',a.j_before_data->>'toolId',
                     a.j_after_data->>'c_tool_id',a.j_before_data->>'c_tool_id',
                     case when a.c_action_code in ('TOOLING_INSTANCE_CREATE','TOOLING_INSTANCE_UPDATE')
                          then (select i.c_tool_id from t_mst_tooling_instance i
                                where i.c_tool_instance_id=a.c_business_id)
                          else a.c_business_id end) end)=:id
        union all
        select 0,null,null,'TOOLING_BASELINE',t.c_tool_id,null,null,'success',t.d_create_time
        from t_mst_tooling_resource t where t.c_tool_id=:id and t.d_create_time is not null
          and not exists (select 1 from t_aud_log_operation_log a where a.c_business_type='tooling'
                and a.c_business_id=t.c_tool_id and a.c_action_code='TOOLING_CREATE')
        )
        select h.*,coalesce(nullif(u.c_display_name,''),u.c_username,h.c_operator_id) actor
        from history h left join t_sys_base_user u on u.c_user_id=h.c_operator_id
        {boundary} order by h.d_create_time desc,h.n_record_seq desc limit :limit"""), params).mappings().all()
    items = []
    for row in rows[:limit]:
        action = row['c_action_code']
        actor = row['actor']
        if action == 'TOOLING_BASELINE':
            actor = '工装主档'
        elif action == 'TOOLING_MATRIX_SYNC' or (action == 'TOOLING_ROUTE_CHANGE' and
                                                 (row['j_after_data'] or {}).get('source') == 'ERP'):
            actor = 'ERP 接口' + (f' · {actor}' if actor else '')
        item = dict(row)
        item['actor'] = actor or '操作人未记录'
        item['summary'] = change_summary(action, row['j_before_data'], row['j_after_data'], row['c_business_id'])
        if not include_snapshots:
            item.pop('j_before_data')
            item.pop('j_after_data')
        items.append(item)
    next_cursor = None
    if len(rows) > limit:
        last = rows[limit-1]
        next_cursor = f"{last['d_create_time'].isoformat()}|{last['n_record_seq']}"
    return {'items': items, 'nextCursor': next_cursor}


@router.get('/joint-plans')
def list_joint_plans(db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE', action='read'))):
    rows=db.execute(text("select c_joint_plan_id,c_joint_plan_code,c_joint_plan_name,j_plan_data from t_mst_tooling_joint_plan where b_enabled=true order by c_joint_plan_code")).mappings().all()
    return {'items':[{'id':r['c_joint_plan_id'],'code':r['c_joint_plan_code'],'name':r['c_joint_plan_name'],**(r['j_plan_data'] or {})} for r in rows]}

@router.post('/joint-plans')
def create_joint_plan(payload: dict, db: Session = Depends(get_db), user=Depends(require_permission('MASTER_DATA_WRITE'))):
    code=str(payload.get('code') or '').strip(); name=str(payload.get('name') or '').strip()
    if not code or not name: raise HTTPException(422,detail={'code':'JOINT_PLAN_REQUIRED','message':'联产方案编码和名称不能为空'})
    pid=str(payload.get('id') or new_id('joint'))
    db.execute(text("insert into t_mst_tooling_joint_plan(c_joint_plan_id,c_joint_plan_code,c_joint_plan_name,j_plan_data,c_created_by) values (:id,:code,:name,cast(:data as jsonb),:user)"),{'id':pid,'code':code,'name':name,'data':json.dumps(payload,ensure_ascii=False,default=str),'user':user['sub']})
    keys = {item['code'] for item in payload.get('tooling') or [] if isinstance(item, dict) and item.get('code')}
    if str(payload.get('mold') or '').strip():
        keys.add(str(payload['mold']).split()[0])
    for tool_id in set(resolve_tool_ids(db, keys).values()):
        record_tool_change(db, user, 'TOOLING_JOINT_PLAN_CREATE', tool_id, after={'id':pid, 'code':code, 'name':name})
    db.commit(); return {'id':pid,'code':code,'status':'created'}
