-- 现场执行基线：真实工装实例、MES 任务/回执和计划冻结事实。
create table if not exists t_mst_tooling_instance (
    c_tool_instance_id varchar(128) primary key,
    c_tool_id varchar(64) not null,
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
alter table t_mst_tooling_resource add column if not exists d_source_update_time timestamptz;
create index if not exists ix_tooling_instance_tool_status on t_mst_tooling_instance(c_tool_id,c_tool_status);
alter table t_mst_product_product add column if not exists j_bom_data jsonb not null default '{}'::jsonb;
alter table t_mst_product_product add column if not exists d_bom_source_update_time timestamptz;
alter table t_ord_base_production_order add column if not exists d_expected_arrival_time timestamptz;
alter table t_aps_task_schedule_task add column if not exists d_source_update_time timestamptz;
create table if not exists t_ord_material_readiness_detail (
    c_order_id varchar(64) not null,
    c_material_id varchar(64) not null,
    n_required_quantity numeric(18,6) not null default 0,
    n_available_quantity numeric(18,6) not null default 0,
    n_shortage_quantity numeric(18,6) not null default 0,
    c_material_ready_status varchar(32) not null default 'UNKNOWN',
    d_expected_arrival_time timestamptz,
    d_source_update_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    primary key (c_order_id,c_material_id)
);
create table if not exists t_int_production_baseline_row (
    c_source_file varchar(128) not null,
    c_source_key varchar(255) not null,
    j_payload jsonb not null,
    d_source_update_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    primary key (c_source_file,c_source_key)
);
