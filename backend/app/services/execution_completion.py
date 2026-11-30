"""Reported task completion tolerance; actual production facts stay unchanged."""
from decimal import Decimal
import json

from sqlalchemy import text
from app.services.ids import new_id

COMPLETION_TOLERANCE = Decimal('300')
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


def report_completion_reason(planned, actual, has_report) -> str | None:
    plan = Decimal(str(planned or 0))
    done = Decimal(str(actual or 0))
    if not has_report or not plan.is_finite() or not done.is_finite() or plan <= 0 or done < 0:
        return None
    if done >= plan:
        return QUANTITY_COMPLETION_REASON
    if plan - done <= COMPLETION_TOLERANCE:
        return TOLERANCE_COMPLETION_REASON
    return None


def reported_task_is_complete(planned, actual, has_report) -> bool:
    return report_completion_reason(planned, actual, has_report) is not None


def remaining_to_schedule(planned, actual, has_report=False, completed=False) -> float:
    if completed or reported_task_is_complete(planned,actual,has_report):
        return 0.0
    return float(max(Decimal('0'),Decimal(str(planned or 0))-Decimal(str(actual or 0))))


def apply_report_completion(db, task_id, event_id, event_type, operator_id):
    """Called in the event transaction, after the validated report is inserted."""
    task=db.execute(text('''select c_task_id,n_plan_quantity,c_task_status
        from t_aps_task_schedule_task where c_task_id=:task for update'''),{'task':task_id}).mappings().one()
    progress=db.execute(text(f'''select progress.* from t_aps_task_schedule_task t
        cross join lateral ({REPORT_PROGRESS_SQL}) progress where t.c_task_id=:task'''), {'task':task_id}).mappings().one()
    actual=progress['actual_quantity']
    reason = ('MES完成报工' if event_type == 'completed' else
              report_completion_reason(task['n_plan_quantity'], actual, progress['report_event_count']))
    completed=task['c_task_status']=='completed'
    by_tolerance = reason == TOLERANCE_COMPLETION_REASON
    if task['c_task_status']!='cancelled' and not completed and reason:
        db.execute(text('''update t_aps_task_schedule_task set c_task_status='completed',
            b_frozen=true,c_freeze_reason=:reason,n_expected_version=n_expected_version+1,
            d_update_time=now() where c_task_id=:task'''),{'task':task_id,'reason':reason})
        db.execute(text('''insert into t_aud_log_operation_log
            (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
            values (:log,:operator,'MES_TASK_COMPLETE','task',:task,cast(:data as jsonb),'success')'''),{
                'log':new_id('audit'),'operator':operator_id,'task':task_id,
                'data':json.dumps({'eventId':event_id,'plannedQuantity':float(task['n_plan_quantity'] or 0),
                    'actualQuantity':float(actual),'remainingQuantity':max(0,float(task['n_plan_quantity'] or 0)-float(actual)),
                    'completionTolerance':float(COMPLETION_TOLERANCE),'completedByTolerance':by_tolerance},ensure_ascii=False),
            })
        completed=True
    return {'taskId':task_id,'taskStatus':'completed' if completed else task['c_task_status'],
            'actualQuantity':float(actual),'completedByTolerance':by_tolerance and completed,
            'completionTolerance':float(COMPLETION_TOLERANCE),
            'rollingQuantity':remaining_to_schedule(task['n_plan_quantity'],actual,progress['report_event_count'],completed)}
