"""Resolve dispatch reservations on a task or its inherited execution history."""
from fastapi import HTTPException
from sqlalchemy import text

PENDING_SCHEDULE = 'pending_schedule'

# Replanned residuals intentionally start with an empty execution history.
DISPATCH_FACT = """select d.c_task_id,d.c_status,d.c_first_batch_id,d.c_schedule_version_id
    from t_int_mes_dispatch_task d
    where d.c_task_id=any(array_prepend(t.c_task_id::text, array(
        select jsonb_array_elements_text(coalesce(t.j_schedule_details->'executionSourceTaskIds','[]'::jsonb)))))
    order by (d.c_status='success') desc,d.d_create_time desc,d.c_task_id limit 1"""


def require_unreserved(db, task_id):
    record = db.execute(text(f"""select fact.c_first_batch_id from t_aps_task_schedule_task t
        cross join lateral ({DISPATCH_FACT}) fact where t.c_task_id=:id"""), {'id':task_id}).scalar()
    if record:
        raise HTTPException(409, detail={'code':'TASK_DISPATCH_PROTECTED',
            'message':f'任务已进入 MES 派工批次 {record}，请在原批次核对回执。'})


def can_change_plan_status(task):
    committed = ((task.get('j_schedule_details') or {}).get('outsourceRule') or {}).get('commitmentId')
    return (task.get('c_task_status') in ('planned', 'ready', 'paused', PENDING_SCHEDULE)
            and task.get('c_order_status') not in ('completed', 'cancelled', 'source_excluded')
            and not task.get('b_frozen') and not task.get('dispatch_batch')
            and not task.get('dispatch_status') and not task.get('c_first_batch_id') and not committed)


def is_plan_paused(task):
    """An unstarted APS pause releases capacity. MES and committed work retain it."""
    return task.get('c_task_status') == 'paused' and can_change_plan_status(task)
