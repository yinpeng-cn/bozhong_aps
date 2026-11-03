alter table t_res_base_resource add column if not exists c_timezone varchar(64) not null default 'Asia/Shanghai';
alter table t_res_calendar_work_calendar add column if not exists c_timezone varchar(64) not null default 'Asia/Shanghai';
update t_res_calendar_work_calendar set c_timezone='Asia/Shanghai' where c_timezone is null or btrim(c_timezone)='';
update t_res_base_resource set c_timezone='Asia/Shanghai' where c_timezone is null or btrim(c_timezone)='';
create table if not exists t_int_mes_dispatch_task (
    c_schedule_version_id varchar(64) not null,
    c_task_id varchar(64) not null,
    c_first_batch_id varchar(128) not null,
    c_status varchar(32) not null default 'reserved',
    c_last_batch_id varchar(128),
    n_retry_count integer not null default 0,
    n_last_http_status integer,
    c_last_error varchar(500),
    d_confirmed_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz not null default now(),
    primary key (c_schedule_version_id,c_task_id)
);
alter table t_int_mes_dispatch_task add column if not exists c_last_batch_id varchar(128);
alter table t_int_mes_dispatch_task add column if not exists n_retry_count integer not null default 0;
alter table t_int_mes_dispatch_task add column if not exists n_last_http_status integer;
alter table t_int_mes_dispatch_task add column if not exists c_last_error varchar(500);
alter table t_int_mes_dispatch_task add column if not exists d_confirmed_time timestamptz;
do $$ begin
  if not exists (select 1 from pg_constraint where conname='ck_mes_dispatch_task_status') then
    alter table t_int_mes_dispatch_task add constraint ck_mes_dispatch_task_status check (c_status in ('reserved','sent','pending','partial','success','failed'));
  end if;
end $$;
create table if not exists t_mst_tooling_changeover_matrix (
    c_matrix_id varchar(64) primary key,
    c_from_tool_instance varchar(128), c_to_tool_instance varchar(128),
    c_from_product varchar(128), c_to_product varchar(128), c_resource_code varchar(128),
    n_changeover_minutes numeric not null default 0,
    n_change_mold_minutes numeric not null default 0,
    n_trial_minutes numeric not null default 0,
    n_cleaning_minutes numeric not null default 0,
    n_line_clear_minutes numeric not null default 0,
    d_source_update_time timestamptz, d_create_time timestamptz not null default now(), d_update_time timestamptz
);
create unique index if not exists uq_tool_changeover_business on t_mst_tooling_changeover_matrix
    (coalesce(c_from_tool_instance,''),coalesce(c_to_tool_instance,''),coalesce(c_from_product,''),coalesce(c_to_product,''),coalesce(c_resource_code,''));
