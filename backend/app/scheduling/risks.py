import json

from sqlalchemy import text

from app.services.ids import new_id


def closed_risk_exists_sql(order, process, risk_type, reason):
    # Order-line and order-process IDs survive schedule-version and task-ID changes.
    # Risks without an order ID remain independent, since there is no safe match.
    return f"""exists (
        select 1 from t_aps_risk_schedule_risk closed
        where closed.c_risk_status='closed'
          and closed.c_order_id={order}
          and closed.c_order_process_id is not distinct from {process}
          and closed.c_risk_type={risk_type}
          and closed.c_reason_code={reason}
    )"""


def persist_deadline_risks(db, version_id):
    closed = closed_risk_exists_sql('t.c_order_id', 't.c_order_process_id', "'交期风险'", "'DUE_LATE'")
    late_tasks = db.execute(text(f"""select t.c_task_id,t.c_order_id,t.c_order_process_id,
        t.d_plan_end_time,o.d_customer_due_time
        from t_aps_task_schedule_task t join t_ord_base_production_order o on o.c_order_id=t.c_order_id
        where t.c_schedule_version_id=:version and t.c_task_status not in ('cancelled','completed','paused','pending_schedule')
          and not exists (select 1 from t_aps_risk_schedule_risk existing
              where existing.c_task_id=t.c_task_id and existing.c_reason_code='DUE_LATE')
          and t.d_plan_end_time>o.d_customer_due_time and not ({closed})"""),
        {'version':version_id}).mappings().all()

    entries = []
    for task in late_tasks:
        planned_end = task['d_plan_end_time'].isoformat()
        due_time = task['d_customer_due_time'].isoformat()
        entries.append({
            'risk':new_id('risk'), 'version':version_id, 'order':task['c_order_id'],
            'process':task['c_order_process_id'], 'task':task['c_task_id'],
            'impact':json.dumps({'reasonCode':'DUE_LATE',
                'reasonText':f"计划完工时间 {planned_end} 超过客户交期 {due_time}",
                'dueTime':due_time, 'plannedEnd':planned_end}, ensure_ascii=False),
        })
    if entries:
        db.execute(text("""insert into t_aps_risk_schedule_risk
            (c_risk_id,c_schedule_version_id,c_order_id,c_order_process_id,c_task_id,c_risk_level,c_risk_type,c_reason_code,j_impact_data)
            values (:risk,:version,:order,:process,:task,'高','交期风险','DUE_LATE',cast(:impact as jsonb))"""), entries)
