create table if not exists t_int_mes_report_inbox (
    c_source_key char(64) primary key,
    c_fingerprint char(64) not null,
    j_report jsonb not null,
    b_present boolean not null default true,
    b_conflict boolean not null default false,
    c_event_id varchar(128) unique,
    c_task_id varchar(64),
    d_event_time timestamptz,
    c_confirmed_by varchar(128),
    d_create_time timestamptz not null default now()
);
