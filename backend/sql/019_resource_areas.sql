create table if not exists t_res_work_area (
    n_record_seq bigint generated always as identity,
    c_work_area_id varchar(64) not null,
    c_work_area_code varchar(128) not null,
    c_work_area_name varchar(255) not null,
    c_workshop_code varchar(128),
    c_area_status varchar(32) not null default '启用',
    d_source_update_time timestamptz,
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_work_area_id),
    unique (c_work_area_code)
);
