-- Preserve solver working duration and setup separately from elapsed wall time.
alter table t_aps_task_schedule_task
    add column if not exists j_schedule_details jsonb not null default '{}'::jsonb;
