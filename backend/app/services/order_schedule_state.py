PREVIEWED_ORDER_SQL = """o.c_order_status='scheduling' and exists (
    select 1 from t_aps_version_schedule_version v
    join t_aps_task_schedule_task t on t.c_schedule_version_id=v.c_schedule_version_id
    where v.c_schedule_status='candidate' and t.c_order_id=o.c_order_id
      and t.c_task_status<>'cancelled'
)"""
