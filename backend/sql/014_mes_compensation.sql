create table if not exists t_int_mes_compensation_task (
    c_compensation_id varchar(64) primary key,
    c_batch_id varchar(128) not null,
    c_schedule_version_id varchar(64) not null,
    c_status varchar(32) not null default 'pending',
    c_reason varchar(500) not null,
    n_retry_count integer not null default 0,
    c_owner_id varchar(64),
    d_last_attempt_time timestamptz,
    d_completed_time timestamptz,
    j_requested_task_ids jsonb not null default '[]'::jsonb,
    j_payload jsonb not null default '{}'::jsonb,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz not null default now(),
    unique (c_schedule_version_id,c_batch_id)
);
alter table t_int_mes_compensation_task add column if not exists j_requested_task_ids jsonb not null default '[]'::jsonb;
create index if not exists idx_mes_compensation_status on t_int_mes_compensation_task(c_status,d_create_time);
