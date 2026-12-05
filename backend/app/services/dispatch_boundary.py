"""Resolve dispatch reservations on a task or its inherited execution history."""
from fastapi import HTTPException
from sqlalchemy import text

PENDING_SCHEDULE = 'pending_schedule'

# Replanned residuals intentionally start with an empty execution history.
DISPATCH_FACT = """select d.c_task_id,d.c_status,d.c_first_batch_id,d.c_schedule_version_id
    from t_int_mes_dispatch_task d
    where d.c_task_id=any(array_prepend(t.c_task_id::text, array(
        select jsonb_array_elements_text(coalesce(t.j_schedule_details->'executionSourceTaskIds','[]'::jsonb)))))
      and (not coalesce(t.j_schedule_details ? 'mesRevision',false) or d.c_task_id=t.c_task_id or exists (
          select 1 from t_aps_task_schedule_task sent where sent.c_task_id=d.c_task_id
          and sent.j_schedule_details->'mesRevision'=t.j_schedule_details->'mesRevision'))
    order by (d.c_status='success') desc,d.d_create_time desc,d.c_task_id limit 1"""


def require_unreserved(db, task_id):
    record = db.execute(text(f"""select coalesce(fact.c_first_batch_id,t.j_schedule_details->'mesRevision'->>'sourceTaskId')
        from t_aps_task_schedule_task t left join lateral ({DISPATCH_FACT}) fact on true
        where t.c_task_id=:id"""), {'id':task_id}).scalar()
    if record:
        raise HTTPException(409, detail={'code':'TASK_DISPATCH_PROTECTED',
            'message':f'任务已进入 MES 派工批次 {record}，请在原批次核对回执。'})


def can_reschedule_dispatch(task):
    return (task.get('c_task_status') == 'dispatched' and task.get('dispatch_status') == 'success'
            and not task.get('report_event_count') and not task.get('b_frozen') and not task.get('c_freeze_reason'))


def dispatch_revision(task):
    if not can_reschedule_dispatch(task) or not task.get('dispatch_task_id'):
        return None
    prior = (task.get('j_schedule_details') or {}).get('mesRevision') or {}
    return {'sourceVersionId':task['c_schedule_version_id'], 'sourceTaskId':task['c_task_id'],
            'externalTaskId':prior.get('externalTaskId') or task['dispatch_task_id']}


def can_change_plan_status(task):
    details = task.get('j_schedule_details') or {}
    committed = (details.get('outsourceRule') or {}).get('commitmentId')
    return (task.get('c_task_status') in ('planned', 'ready', 'paused', PENDING_SCHEDULE)
            and task.get('c_order_status') not in ('completed', 'cancelled', 'source_excluded')
            and not task.get('b_frozen') and not task.get('dispatch_batch')
            and not task.get('dispatch_status') and not task.get('c_first_batch_id') and not committed
            and not details.get('mesRevision'))


def is_plan_paused(task):
    """An unstarted APS pause releases capacity. MES and committed work retain it."""
    return task.get('c_task_status') == 'paused' and can_change_plan_status(task)
