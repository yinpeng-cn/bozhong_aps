"""Reported task completion tolerance; actual production facts stay unchanged."""
from decimal import Decimal
import json

from sqlalchemy import text
from app.services.ids import new_id

COMPLETION_TOLERANCE = Decimal('300')
TOLERANCE_COMPLETION_REASON = '报工剩余量不超过300，默认完成'


def reported_task_is_complete(planned, actual, has_report) -> bool:
    plan=Decimal(str(planned or 0))
    done=Decimal(str(actual or 0))
    return bool(has_report and plan.is_finite() and done.is_finite()
                and plan > 0 and done >= 0 and plan-done <= COMPLETION_TOLERANCE)


def remaining_to_schedule(planned, actual, has_report=False, completed=False) -> float:
    if completed or reported_task_is_complete(planned,actual,has_report):
        return 0.0
    return float(max(Decimal('0'),Decimal(str(planned or 0))-Decimal(str(actual or 0))))


def apply_report_completion(db, task_id, event_id, event_type, operator_id):
    """Called in the event transaction, after the validated report is inserted."""
    task=db.execute(text('''select c_task_id,n_plan_quantity,c_task_status
        from t_aps_task_schedule_task where c_task_id=:task for update'''),{'task':task_id}).mappings().one()
    progress=db.execute(text('''select coalesce(sum(n_report_quantity),0) as actual_quantity,
        count(*) as report_event_count from t_mes_actual_execution
        where c_task_id=:task and c_event_type in ('report','completed')'''),{'task':task_id}).mappings().one()
    actual=progress['actual_quantity']
    qualified=reported_task_is_complete(task['n_plan_quantity'],actual,progress['report_event_count'])
    completed=task['c_task_status']=='completed'
    auto_completed=qualified and event_type!='completed'
    if task['c_task_status']!='cancelled' and not completed and (qualified or event_type=='completed'):
        reason=TOLERANCE_COMPLETION_REASON if auto_completed else 'MES完成报工'
        db.execute(text('''update t_aps_task_schedule_task set c_task_status='completed',
            b_frozen=true,c_freeze_reason=:reason,n_expected_version=n_expected_version+1,
            d_update_time=now() where c_task_id=:task'''),{'task':task_id,'reason':reason})
        db.execute(text('''insert into t_aud_log_operation_log
            (c_log_id,c_operator_id,c_action_code,c_business_type,c_business_id,j_after_data,c_result_status)
            values (:log,:operator,'MES_TASK_COMPLETE','task',:task,cast(:data as jsonb),'success')'''),{
                'log':new_id('audit'),'operator':operator_id,'task':task_id,
                'data':json.dumps({'eventId':event_id,'plannedQuantity':float(task['n_plan_quantity'] or 0),
                    'actualQuantity':float(actual),'remainingQuantity':max(0,float(task['n_plan_quantity'] or 0)-float(actual)),
                    'completionTolerance':float(COMPLETION_TOLERANCE),'completedByTolerance':auto_completed},ensure_ascii=False),
            })
        completed=True
    return {'taskId':task_id,'taskStatus':'completed' if completed else task['c_task_status'],
            'actualQuantity':float(actual),'completedByTolerance':bool(auto_completed and completed),
            'completionTolerance':float(COMPLETION_TOLERANCE),
            'rollingQuantity':remaining_to_schedule(task['n_plan_quantity'],actual,progress['report_event_count'],completed)}
