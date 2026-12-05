"""MES quantities and execution history, independent of ERP order status."""
from decimal import Decimal

from sqlalchemy import text

COMPLETION_TOLERANCE = Decimal('0')
TOLERANCE_COMPLETION_REASON = '报工剩余量不超过300，默认完成'
QUANTITY_COMPLETION_REASON = '累计报工已达到或超过任务计划数量'


# Repeated inheritance follows the original MES events, without copying them.
# A newly scheduled remainder starts with its own empty event history.
REPORT_PROGRESS_SQL = """select coalesce(sum(e.n_report_quantity),0) as actual_quantity,
    count(*) as report_event_count, coalesce(bool_or(e.c_event_type='completed'),false) as explicit_completion,
    coalesce(max(e.d_event_time) filter (where e.c_event_type='completed'),
               max(e.d_event_time)) as last_production_report_at
    from t_mes_actual_execution e where e.c_event_type in ('report','completed')
    and e.c_task_id = any(array_prepend(t.c_task_id::text, array(select jsonb_array_elements_text(
        coalesce(t.j_schedule_details->'executionSourceTaskIds','[]'::jsonb)))))"""


ACTIVE_PRODUCTION_STATUSES = frozenset({'running', 'in_progress'})


def production_in_progress(task):
    if task.get('explicit_completion'):
        return False
    status = task.get('c_task_status')
    return status in ACTIVE_PRODUCTION_STATUSES or (status == 'dispatched' and (task.get('actual_quantity') or 0) > 0)


def overdue_production_resources(rows, at):
    return {task['c_resource_id'] for task in rows if task.get('c_resource_id')
            and production_in_progress(task)
            and (task.get('d_plan_end_time') is None or task['d_plan_end_time'] <= at)}


def remaining_to_schedule(planned, actual, has_report=False, completed=False) -> float:
    if completed:
        return 0.0
    return float(max(Decimal('0'), Decimal(str(planned or 0)) - Decimal(str(actual or 0))))


def report_progress(db, task_id):
    row = db.execute(text(f"""select t.n_plan_quantity,t.c_task_status,p.actual_quantity
        from t_aps_task_schedule_task t cross join lateral ({REPORT_PROGRESS_SQL}) p
        where t.c_task_id=:id"""), {'id':task_id}).mappings().one()
    return {'taskId':task_id,'taskStatus':row['c_task_status'],'actualQuantity':float(row['actual_quantity']),
            'completedByTolerance':False,'completionTolerance':0,
            'rollingQuantity':remaining_to_schedule(row['n_plan_quantity'],row['actual_quantity'])}
