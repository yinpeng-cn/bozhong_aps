from fastapi import APIRouter, Depends, HTTPException
import json
from datetime import datetime, timezone
from app.services.ids import new_id
from sqlalchemy import text
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.scheduling.risks import closed_risk_exists_sql
from app.security import get_current_user, require_permission

router=APIRouter(prefix='/aps/risks',tags=['risk'])
@router.get('')
def risks(status: str|None=None, level: str|None=None, db: Session=Depends(get_db), user=Depends(require_permission('AUDIT', action='read'))):
    closed = closed_risk_exists_sql('r.c_order_id', 'r.c_order_process_id', 'r.c_risk_type', 'r.c_reason_code')
    # Also hide duplicates already generated in another version before the closure.
    where=[f"(r.c_risk_status='closed' or not ({closed}))"]; p={}
    if status: where.append('r.c_risk_status=:status'); p['status']=status
    if level: where.append('r.c_risk_level=:level'); p['level']=level
    rows=db.execute(text(f"""select r.*, p.c_process_name, p.c_process_code, t.c_resource_id, machine.c_workshop_code,
        coalesce(t.j_schedule_details#>>'{{routeConstraints,outsourceRule,mode}}',
            p.j_process_constraints#>>'{{outsourceRule,mode}}') as outsource_mode,
        o.c_product_id,o.c_specification,o.n_order_quantity,
        o.c_material_ready_status, o.d_customer_due_time
        from t_aps_risk_schedule_risk r
        left join t_aps_task_schedule_task t on t.c_task_id=r.c_task_id
        left join t_res_base_resource machine on machine.c_resource_id=t.c_resource_id
        left join t_ord_route_order_process op on op.c_order_process_id=r.c_order_process_id
        left join t_mst_route_process p on p.c_process_id=op.c_process_id
        left join t_ord_base_production_order o on o.c_order_id=r.c_order_id
        where {' and '.join(where)}
        order by case r.c_risk_level when '高' then 1 when '中' then 2 else 3 end,r.d_create_time desc"""),p).mappings().all()
    return {'items':[dict(x) for x in rows]}

@router.post('/{risk_id}/close')
def close_risk(risk_id: str, payload: dict | None = None, db: Session = Depends(get_db), user=Depends(require_permission('RISK_CLOSE'))):
    row = db.execute(text("""update t_aps_risk_schedule_risk
        set c_risk_status='closed',c_owner_id=:owner,d_closed_time=now()
        where c_risk_id=:id and c_risk_status in ('open','processing')
        returning c_order_id,c_order_process_id,c_risk_type,c_reason_code,c_schedule_version_id"""),
        {'owner':user['sub'],'id':risk_id}).mappings().first()
    if not row:
        raise HTTPException(404,detail={'code':'RISK_NOT_FOUND_OR_CLOSED','message':'风险不存在或已关闭'})
    decision = {'status':'closed', 'orderId':row['c_order_id'], 'orderProcessId':row['c_order_process_id'],
                'riskType':row['c_risk_type'], 'reasonCode':row['c_reason_code'],
                'scheduleVersionId':row['c_schedule_version_id']}
    db.execute(text("""insert into t_aud_log_operation_log
        (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
        values (:log,:owner,'RISK_CLOSE','risk',:id,cast(:after as jsonb),'success')"""),
        {'log':new_id('audit'),'owner':user['sub'],'id':risk_id,'after':json.dumps(decision,ensure_ascii=False)})
    db.commit()
    return {'riskId':risk_id,'status':'closed','appliesToFutureSchedules':bool(row['c_order_id'])}

@router.post('/by-order/{order_id}/status')
def update_order_risk_status(order_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('RISK_CLOSE'))):
    status=str(payload.get('status') or '').lower()
    mapped={'处理中':'processing','processing':'processing','待确认':'open','open':'open','已关闭':'closed','closed':'closed'}.get(status)
    if mapped not in {'open','processing','closed'}:
        raise HTTPException(422,detail={'code':'RISK_STATUS_INVALID','message':'风险状态必须为 open、processing 或 closed'})
    result=db.execute(text("update t_aps_risk_schedule_risk set c_risk_status=:status,c_owner_id=:owner,d_closed_time=case when :status='closed' then now() else null end where c_order_id=:order and c_risk_status<>'closed'"),{'status':mapped,'owner':user['sub'],'order':order_id})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'RISK_STATUS','risk',:id,cast(:after as jsonb),'success')"),{'log':new_id('audit'),'user':user['sub'],'id':order_id,'after':json.dumps({'status':mapped,'updated':result.rowcount},ensure_ascii=False)})
    db.commit(); return {'orderId':order_id,'status':mapped,'updated':result.rowcount}


@router.post('/{risk_id}/actions')
def apply_risk_action(risk_id: str, payload: dict, db: Session=Depends(get_db), user=Depends(require_permission('RISK_CLOSE'))):
    """Record a concrete recommendation action and move the risk to processing."""
    action=str(payload.get('action') or '').strip().lower()
    allowed={'overtime','device','sequence','rolling','material','material-release','outsource','report'}
    if action not in allowed:
        raise HTTPException(422, detail={'code':'RISK_ACTION_INVALID','message':'风险处理措施不在允许范围内'})
    row=db.execute(text('select c_risk_id,c_order_id,c_risk_status,j_impact_data from t_aps_risk_schedule_risk where c_risk_id=:id for update'), {'id':risk_id}).mappings().first()
    if not row: raise HTTPException(404, detail={'code':'RISK_NOT_FOUND','message':'风险不存在'})
    if row['c_risk_status']=='closed':
        raise HTTPException(409, detail={'code':'RISK_ALREADY_CLOSED','message':'风险已关闭，请刷新清单'})
    impact=row['j_impact_data'] if isinstance(row['j_impact_data'],dict) else json.loads(row['j_impact_data'] or '{}')
    impact={**impact,'lastAction':action,'lastActionPayload':payload.get('payload') or {},'lastActionBy':user['sub'],'lastActionAt':datetime.now(timezone.utc).isoformat()}
    db.execute(text("update t_aps_risk_schedule_risk set c_risk_status='processing',c_owner_id=:owner,j_impact_data=cast(:impact as jsonb),d_closed_time=null where c_risk_id=:id"), {'owner':user['sub'],'impact':json.dumps(impact,ensure_ascii=False,default=str),'id':risk_id})
    db.execute(text("insert into t_aud_log_operation_log(c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status) values(:log,:user,'RISK_ACTION','risk',:id,cast(:after as jsonb),'success')"), {'log':new_id('audit'),'user':user['sub'],'id':risk_id,'after':json.dumps({'action':action,'payload':payload.get('payload') or {},'status':'processing'},ensure_ascii=False,default=str)})
    db.commit(); return {'riskId':risk_id,'orderId':row['c_order_id'],'action':action,'status':'processing'}
