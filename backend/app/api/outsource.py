import json
from decimal import Decimal, InvalidOperation
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.adoption_baseline import lock_plan_writer
from app.scheduling.outsource_capacity import assess_outsource
from app.scheduling.outsource_inputs import load_order_policies, effective_order_steps, process_policy
from app.services.mes_dispatch import refresh_order_execution

router=APIRouter(prefix='/aps/outsource-tasks',tags=['outsource'])

@router.get('')
def list_tasks(db: Session=Depends(get_db), user=Depends(require_permission('OUTSOURCE_MANAGE', action='read'))):
    rows=db.execute(text('select * from t_aps_outsource_task order by d_create_time desc')).mappings().all()
    return {'items':[dict(x) for x in rows]}

def _find(db, task_id):
    row=db.execute(text('select * from t_aps_outsource_task where c_task_id=:id for update'),{'id':task_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'OUTSOURCE_TASK_NOT_FOUND','message':'委外任务不存在'})
    return row

def _quantity(value):
    try:
        result = Decimal(str(value))
        if result.is_finite() and 0 < result < 10**12 and result == result.quantize(Decimal('0.000001')):
            return result
    except (InvalidOperation, TypeError, ValueError):
        pass
    raise HTTPException(422, detail={'code':'OUTSOURCE_QUANTITY_INVALID','message':'请输入大于零的数量，最多保留六位小数。'})


def _lot(db, reference, process, quantity, *, user=None):
    # Resolve older pool display numbers before locking the canonical order line.
    matches = db.execute(text("""with pool as (
        select c_order_id,c_order_no,c_order_line_no,count(*) over(partition by c_order_no) as lines,
            row_number() over(partition by c_order_no order by c_order_id) as seq
        from t_ord_base_production_order where not b_source_excluded and c_order_status<>'source_excluded')
        select c_order_id from pool where c_order_id=:ref or
            (case when lines=1 then c_order_no else c_order_no||'-'||
            case when length(coalesce(nullif(c_order_line_no,''),seq::text))<2 then '0' else '' end||
            coalesce(nullif(c_order_line_no,''),seq::text) end)=:ref"""), {'ref':reference}).scalars().all()
    if reference in matches:
        matches = [reference]
    if len(matches) != 1:
        raise HTTPException(422, detail={'code':'OUTSOURCE_ORDER_INVALID','message':'请选择唯一且仍在计划池的订单行。'})
    oid = matches[0]
    order = db.execute(text("""select n_order_quantity from t_ord_base_production_order
        where c_order_id=:id and not b_source_excluded and c_order_status not in ('completed','cancelled','source_excluded')
        for update"""), {'id':oid}).scalar()
    if order is None:
        raise HTTPException(409, detail={'code':'OUTSOURCE_ORDER_CLOSED','message':'订单已关闭或移出计划池。'})
    if user:
        from app.api.orders import _require_order_scope
        scope=db.execute(text('select c_order_id,c_customer_id from t_ord_base_production_order where c_order_id=:id'),{'id':oid}).mappings().one()
        _require_order_scope(db,user['sub'],scope,permission_code='OUTSOURCE_MANAGE',action='read')
    policy = load_order_policies(db,[oid]).get(oid,{})
    steps = [s for s in effective_order_steps(db,oid,policy) if process in (s['c_process_code'],s['c_process_name'])]
    if len(steps) != 1:
        raise HTTPException(422, detail={'code':'OUTSOURCE_PROCESS_INVALID','message':'请选择生效路线上的唯一工序编码。'})
    step = steps[0]
    if step.get('plan_quantity_issue'):
        raise HTTPException(422, detail={'code':'OPERATION_QUANTITY_UNRESOLVED','message':step['plan_quantity_issue']})
    accounted = db.execute(text("""select coalesce(sum(e.n_report_quantity),0) from t_mes_actual_execution e
        join t_ord_route_order_process op on op.c_order_process_id=e.c_order_process_id
        where op.c_order_id=:id and op.c_process_id=:process and e.c_event_type in ('report','completed')"""),
        {'id':oid,'process':step['c_process_id']}).scalar_one()
    available = step['n_planned_quantity'] - accounted if isinstance(policy.get('imposition'), dict) else (
        min(order, step.get('n_planned_quantity') or order) - accounted)
    if quantity is not None and quantity > available:
        raise HTTPException(422, detail={'code':'OUTSOURCE_QTY_EXCEEDS_ORDER','availableQuantity':str(max(0,available)),'message':f'本工序剩余可委外数量为 {max(0,available):f} 件。'})
    constraints, _ = process_policy(policy,step['c_process_name'],step['c_process_code'],step['j_process_constraints'],step.get('saved_route'))
    rule = constraints.get('outsourceRule') or {}
    if quantity is None:
        return oid,step,rule,max(0,available)
    lot, error = assess_outsource(rule, {'process_code':step['c_process_code']}, quantity, 3652058*1440)
    if not lot or (rule.get('mode') == '必须委外' and quantity != available):
        raise HTTPException(422, detail={'code':error[0] if error else 'OUTSOURCE_ROUTE_INVALID',
            'message':error[1] if error else '请核对加工方式；必须委外的工序需覆盖全部剩余数量。'})
    return oid, step, rule, available - quantity


@router.get('/available')
def available_quantity(order_id: str, process: str, db: Session=Depends(get_db),
                       user=Depends(require_permission('OUTSOURCE_MANAGE',action='read'))):
    oid,step,rule,remaining=_lot(db,order_id,process,None,user=user)
    return {'orderId':oid,'processCode':step['c_process_code'],'rule':rule,'availableQuantity':remaining}


@router.post('')
def create_task(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('OUTSOURCE_MANAGE'))):
    lock_plan_writer(db)
    task_id=str(payload.get('id') or new_id('out'))
    quantity = _quantity(payload.get('outsourceQty',payload.get('qty')))
    reference = str(payload.get('orderId') or payload.get('order') or '')
    oid, step, rule, self_qty = _lot(db,reference,str(payload.get('process') or ''),quantity,user=user)
    # Locate a pre-upgrade draft under either display name before creating a new one.
    aliases = list({oid, reference, *load_order_policies(db,[oid])[oid]['orderAliases']})
    prior = db.execute(text("""select c_task_id,c_order_id,c_process,c_task_status from t_aps_outsource_task
        where c_order_id=any(:orders) and c_process=any(:steps) for update"""),
        {'orders':aliases,'steps':[step['c_process_code'],step['c_process_name']]}).mappings().all()
    if len(prior)>1 or (prior and prior[0]['c_task_status']!='待确认'):
        raise HTTPException(409,detail={'code':'OUTSOURCE_ALREADY_CONFIRMED','message':'已有委外承诺，请刷新并核对原单。'})
    vals={'id':prior[0]['c_task_id'] if prior else task_id,'order':prior[0]['c_order_id'] if prior else oid,
          'product':payload.get('product'),'spec':payload.get('spec'),
          'process':prior[0]['c_process'] if prior else step['c_process_code'],'qty':quantity,'self_qty':self_qty,
          'supplier':rule.get('supplier'),'lead':rule['leadTimeDays'],'status':'待确认','returned':0,
          'extra':json.dumps({**payload,'outsourceQty':str(quantity),'processLabel':step['c_process_name'],
                              'orderId':oid,'orderAliases':aliases},ensure_ascii=False)}
    saved = db.execute(text('''insert into t_aps_outsource_task(c_task_id,c_order_id,c_product,c_specification,c_process,n_quantity,n_self_quantity,c_supplier,n_lead_time_days,c_task_status,n_returned_quantity,j_extra_data) values(:id,:order,:product,:spec,:process,:qty,:self_qty,:supplier,:lead,:status,:returned,cast(:extra as jsonb)) on conflict(c_order_id,c_process) do update set n_quantity=excluded.n_quantity,n_self_quantity=excluded.n_self_quantity,c_supplier=excluded.c_supplier,n_lead_time_days=excluded.n_lead_time_days,j_extra_data=excluded.j_extra_data,d_update_time=now() where t_aps_outsource_task.c_task_status='待确认' returning c_task_id'''),vals).scalar()
    if not saved: raise HTTPException(409,detail={'code':'OUTSOURCE_ALREADY_CONFIRMED','message':'已确认的委外任务不能更改数量或提前期'})
    db.commit(); return {'taskId':saved,'status':'saved'}

@router.post('/{task_id}/confirm')
def confirm(task_id:str, db:Session=Depends(get_db), user=Depends(require_permission('OUTSOURCE_MANAGE'))):
    lock_plan_writer(db)
    # Use the same order -> outsourcing row lock order as draft saves.
    preview = db.execute(text('select * from t_aps_outsource_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if preview and preview['c_task_status']=='待确认':
        qty = _quantity((preview['j_extra_data'] or {}).get('outsourceQty',preview['n_quantity']))
        _, _, rule, self_qty = _lot(db,preview['c_order_id'],preview['c_process'],qty,user=user)
    row = _find(db,task_id)
    if row['c_task_status']=='待确认' and (row != preview or row['n_self_quantity'] != self_qty or
            Decimal(str(rule['leadTimeDays'])) != row['n_lead_time_days'] or rule.get('supplier') != row['c_supplier']):
        raise HTTPException(409, detail={'code':'OUTSOURCE_DRAFT_CHANGED','message':'订单、工艺或委外单已变化，请重新保存并确认。'})
    if row['c_task_status'] != '待确认': return {'taskId':task_id,'status':row['c_task_status']}
    db.execute(text("update t_aps_outsource_task set c_task_status='已确认待发出',d_confirmed_time=now(),d_update_time=now() where c_task_id=:id"),{'id':task_id}); db.commit(); return {'taskId':task_id,'status':'已确认待发出'}

@router.post('/{task_id}/receive')
def receive(task_id:str,payload:dict,db:Session=Depends(get_db),user=Depends(require_permission('OUTSOURCE_MANAGE'))):
    lock_plan_writer(db)
    row=_find(db,task_id)
    if row['c_task_status'] not in ('已确认待发出','已回厂验收','已完成'):
        raise HTTPException(409,detail={'code':'OUTSOURCE_CONFIRM_REQUIRED','message':'请先确认委外任务'})
    required = _quantity((row['j_extra_data'] or {}).get('outsourceQty') or row['n_quantity'])
    qty = _quantity(payload.get('returnedQty', required))
    if row['c_task_status'] in ('已回厂验收','已完成'):
        if qty != row['n_returned_quantity']:
            raise HTTPException(409, detail={'code':'OUTSOURCE_RECEIPT_CONFLICT','message':'该批次已验收，重复提交的数量不同。'})
        return {'taskId':task_id,'status':row['c_task_status']}
    if qty != required:
        raise HTTPException(409, detail={'code':'OUTSOURCE_QTY_SHORT' if qty < required else 'OUTSOURCE_QTY_EXCESS',
            'message':f'本批确认委外 {required:f} 件，回厂数量有差异，请核对后验收。'})
    returned = db.execute(text("""update t_aps_outsource_task set n_returned_quantity=:qty,c_task_status='已回厂验收',
        d_returned_time=coalesce(:at,now()),d_update_time=now() where c_task_id=:id returning d_returned_time"""),
        {'id':task_id,'qty':qty,'at':payload.get('returnedAt')}).scalar_one()
    # Preserve the original plan dates while recording the real handoff. The
    # next rolling plan can start downstream work at the actual return time.
    scheduled = db.execute(text("""select t.c_task_id,t.c_order_id,t.c_schedule_version_id,t.n_plan_quantity,p.c_process_name,p.c_process_code
        from t_aps_task_schedule_task t join t_aps_version_schedule_version v on v.c_schedule_version_id=t.c_schedule_version_id
        join t_ord_route_order_process op on op.c_order_process_id=t.c_order_process_id
        join t_mst_route_process p on p.c_process_id=op.c_process_id
        where v.c_schedule_status='formal' and t.j_schedule_details->>'processingMode'='outsource'
          and t.c_task_status not in ('completed','cancelled') and (p.c_process_name=:process or p.c_process_code=:process)
        order by t.c_order_id,t.d_plan_start_time,t.c_task_id for update of t"""), {'process':row['c_process']}).mappings().all()
    policies = load_order_policies(db, {r['c_order_id'] for r in scheduled})
    available = float(required)
    affected = {}
    for plan in scheduled:
        fact = policies.get(plan['c_order_id'], {}).get('commitments', {}).get(row['c_process']) or {}
        quantity = float(plan['n_plan_quantity'])
        if fact.get('id') == task_id and available >= quantity:
            available -= quantity
            db.execute(text("""update t_aps_task_schedule_task set c_task_status='completed',b_frozen=true,
                c_freeze_reason='委外回厂验收',n_expected_version=n_expected_version+1,
                j_schedule_details=j_schedule_details || cast(:received as jsonb),d_update_time=now() where c_task_id=:task"""),
                {'task':plan['c_task_id'],'received':json.dumps({'returnedAt':returned.isoformat(),'outsourceTaskId':task_id})})
            affected.setdefault(plan['c_schedule_version_id'],set()).add(plan['c_order_id'])
    for version,order_ids in affected.items():
        refresh_order_execution(db, version, order_ids)
    db.commit()
    return {'taskId':task_id,'status':'已回厂验收'}
