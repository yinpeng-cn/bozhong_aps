import json
from math import isfinite
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user, require_permission
from app.services.ids import new_id
from app.services.adoption_baseline import lock_plan_writer
from app.scheduling.outsource_inputs import load_order_policies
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

@router.post('')
def create_task(payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('OUTSOURCE_MANAGE'))):
    lock_plan_writer(db)
    task_id=str(payload.get('id') or new_id('out'))
    vals={'id':task_id,'order':str(payload.get('orderId') or payload.get('order') or ''),'product':payload.get('product'),'spec':payload.get('spec'),'process':payload.get('process'),'qty':payload.get('outsourceQty') or payload.get('qty') or 0,'self_qty':payload.get('selfQty') or 0,'supplier':payload.get('supplier'),'lead':payload.get('leadTimeDays') or 0,'status':'待确认','returned':payload.get('returnedQty') or 0,'extra':json.dumps(payload,ensure_ascii=False,default=str)}
    if not vals['order'] or not vals['process']: raise HTTPException(422,detail={'code':'OUTSOURCE_REQUIRED','message':'订单和工序不能为空'})
    try:
        valid = all(isfinite(float(vals[key])) and float(vals[key]) >= 0 for key in ('qty','self_qty','lead')) and float(vals['qty'])>0
    except (ValueError, TypeError, OverflowError):
        valid = False
    if not valid: raise HTTPException(422,detail={'code':'OUTSOURCE_QUANTITY_INVALID','message':'委外数量须大于零，提前期和自制数量须为非负数'})
    saved = db.execute(text('''insert into t_aps_outsource_task(c_task_id,c_order_id,c_product,c_specification,c_process,n_quantity,n_self_quantity,c_supplier,n_lead_time_days,c_task_status,n_returned_quantity,j_extra_data) values(:id,:order,:product,:spec,:process,:qty,:self_qty,:supplier,:lead,:status,:returned,cast(:extra as jsonb)) on conflict(c_order_id,c_process) do update set n_quantity=excluded.n_quantity,n_self_quantity=excluded.n_self_quantity,c_supplier=excluded.c_supplier,n_lead_time_days=excluded.n_lead_time_days,j_extra_data=excluded.j_extra_data,d_update_time=now() where t_aps_outsource_task.c_task_status='待确认' returning c_task_id'''),vals).scalar()
    if not saved: raise HTTPException(409,detail={'code':'OUTSOURCE_ALREADY_CONFIRMED','message':'已确认的委外任务不能更改数量或提前期'})
    db.commit(); return {'taskId':saved,'status':'saved'}

@router.post('/{task_id}/confirm')
def confirm(task_id:str, db:Session=Depends(get_db), user=Depends(require_permission('OUTSOURCE_MANAGE'))):
    lock_plan_writer(db)
    row = _find(db,task_id)
    if row['c_task_status'] != '待确认': return {'taskId':task_id,'status':row['c_task_status']}
    db.execute(text("update t_aps_outsource_task set c_task_status='已确认待发出',d_confirmed_time=now(),d_update_time=now() where c_task_id=:id"),{'id':task_id}); db.commit(); return {'taskId':task_id,'status':'已确认待发出'}

@router.post('/{task_id}/receive')
def receive(task_id:str,payload:dict,db:Session=Depends(get_db),user=Depends(require_permission('OUTSOURCE_MANAGE'))):
    lock_plan_writer(db)
    row=_find(db,task_id)
    if row['c_task_status'] not in ('已确认待发出','已回厂验收','已完成'):
        raise HTTPException(409,detail={'code':'OUTSOURCE_CONFIRM_REQUIRED','message':'请先确认委外任务'})
    if row['c_task_status'] in ('已回厂验收','已完成'):
        return {'taskId':task_id,'status':row['c_task_status']}
    required = (row['j_extra_data'] or {}).get('outsourceQty') or row['n_quantity']
    qty = payload.get('returnedQty', required)
    try:
        sufficient = isfinite(float(qty)) and float(qty) >= float(required)
    except (ValueError, TypeError, OverflowError):
        sufficient = False
    if not sufficient: raise HTTPException(409,detail={'code':'OUTSOURCE_QTY_SHORT','message':'回厂数量不足'})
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
