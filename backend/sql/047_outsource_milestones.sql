-- A same-day, zero-lead external operation is an instantaneous handoff.
begin;
alter table t_aps_task_schedule_task drop constraint if exists ck_schedule_task_time_order;
alter table t_aps_task_schedule_task add constraint ck_schedule_task_time_order check (
    d_plan_start_time is null or d_plan_end_time is null or d_plan_start_time < d_plan_end_time
    or (d_plan_start_time = d_plan_end_time and c_resource_id is null
        and coalesce(j_schedule_details->>'processingMode','') = 'outsource')
);
commit;
