-- 工装台账扩展：实例、工序绑定、APS本地不可用时段均持久化。
create table if not exists t_mst_tooling_instance (
    c_tool_instance_id varchar(128) primary key,
    c_tool_id varchar(64) not null references t_mst_tooling_resource(c_tool_id),
    c_instance_code varchar(128) not null unique,
    c_tool_status varchar(64) not null default 'available',
    c_workshop_code varchar(128),
    c_resource_code varchar(128),
    j_product_ids jsonb not null default '[]'::jsonb,
    j_process_codes jsonb not null default '[]'::jsonb,
    c_specification varchar(255),
    d_calibration_due_time timestamptz,
    d_source_update_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz
);
create table if not exists t_mst_tooling_process_binding (
    c_binding_id varchar(64) primary key,
    c_tool_id varchar(64) not null references t_mst_tooling_resource(c_tool_id),
    c_process_code varchar(128) not null,
    c_process_name varchar(255),
    c_status varchar(32) not null default 'active',
    c_created_by varchar(64),
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique(c_tool_id,c_process_code)
);
create table if not exists t_mst_tooling_unavailability (
    c_unavailable_id varchar(64) primary key,
    c_tool_id varchar(64) not null references t_mst_tooling_resource(c_tool_id),
    c_tool_instance_id varchar(128),
    d_start_time timestamptz not null,
    d_end_time timestamptz not null,
    c_reason varchar(500),
    c_status varchar(32) not null default 'active',
    c_source varchar(32) not null default 'APS_MANUAL',
    c_created_by varchar(64),
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    constraint ck_tooling_unavailability_order check (d_end_time > d_start_time)
);
create index if not exists ix_tooling_unavailable_tool_time on t_mst_tooling_unavailability(c_tool_id,d_start_time,d_end_time);
