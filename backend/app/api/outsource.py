import json
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.security import get_current_user
from app.services.ids import new_id

router=APIRouter(prefix='/aps/outsource-tasks',tags=['outsource'])

@router.get('')
def list_tasks(db: Session=Depends(get_db), user=Depends(get_current_user)):
    rows=db.execute(text('select * from t_aps_outsource_task order by d_create_time desc')).mappings().all()
    return {'items':[dict(x) for x in rows]}

def _find(db, task_id):
    row=db.execute(text('select * from t_aps_outsource_task where c_task_id=:id'),{'id':task_id}).mappings().first()
    if not row: raise HTTPException(404,detail={'code':'OUTSOURCE_TASK_NOT_FOUND','message':'委外任务不存在'})
    return row

@router.post('')
def create_task(payload: dict, db: Session=Depends(get_db), user=Depends(get_current_user)):
    task_id=str(payload.get('id') or new_id('out'))
    vals={'id':task_id,'order':str(payload.get('orderId') or payload.get('order') or ''),'product':payload.get('product'),'spec':payload.get('spec'),'process':payload.get('process'),'qty':payload.get('qty') or payload.get('outsourceQty') or 0,'self_qty':payload.get('selfQty') or 0,'supplier':payload.get('supplier'),'lead':payload.get('leadTimeDays') or 0,'status':payload.get('status','待确认'),'returned':payload.get('returnedQty') or 0,'extra':json.dumps(payload,ensure_ascii=False,default=str)}
    if not vals['order'] or not vals['process']: raise HTTPException(422,detail={'code':'OUTSOURCE_REQUIRED','message':'订单和工序不能为空'})
    db.execute(text('''insert into t_aps_outsource_task(c_task_id,c_order_id,c_product,c_specification,c_process,n_quantity,n_self_quantity,c_supplier,n_lead_time_days,c_task_status,n_returned_quantity,j_extra_data) values(:id,:order,:product,:spec,:process,:qty,:self_qty,:supplier,:lead,:status,:returned,cast(:extra as jsonb)) on conflict(c_order_id,c_process) do update set n_quantity=excluded.n_quantity,n_self_quantity=excluded.n_self_quantity,c_supplier=excluded.c_supplier,n_lead_time_days=excluded.n_lead_time_days,j_extra_data=excluded.j_extra_data,d_update_time=now()'''),vals)
    db.commit(); return {'taskId':task_id,'status':'saved'}

@router.post('/{task_id}/confirm')
def confirm(task_id:str, db:Session=Depends(get_db), user=Depends(get_current_user)):
    _find(db,task_id); db.execute(text("update t_aps_outsource_task set c_task_status='已确认待发出',d_confirmed_time=now(),d_update_time=now() where c_task_id=:id"),{'id':task_id}); db.commit(); return {'taskId':task_id,'status':'已确认待发出'}

@router.post('/{task_id}/receive')
def receive(task_id:str,payload:dict,db:Session=Depends(get_db),user=Depends(get_current_user)):
    row=_find(db,task_id); qty=payload.get('returnedQty') or row['n_quantity'];
    if float(qty)<float(row['n_quantity']): raise HTTPException(409,detail={'code':'OUTSOURCE_QTY_SHORT','message':'回厂数量不足'})
    db.execute(text("update t_aps_outsource_task set n_returned_quantity=:qty,c_task_status='已回厂验收',d_returned_time=coalesce(:at,now()),d_update_time=now() where c_task_id=:id"),{'id':task_id,'qty':qty,'at':payload.get('returnedAt')}); db.commit(); return {'taskId':task_id,'status':'已回厂验收'}
