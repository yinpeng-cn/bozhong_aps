-- 博众 APS 初始核心数据模型
-- 规则：UTC 存储；业务关联由应用层校验；不声明 FK。

create table if not exists t_sys_base_user (
    n_record_seq bigint generated always as identity,
    c_user_id varchar(64) not null,
    c_username varchar(128) not null,
    c_display_name varchar(128) not null,
    c_password_hash varchar(255) not null,
    c_user_status varchar(32) not null default 'active',
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_user_id),
    unique (c_username)
);

create table if not exists t_sys_base_role (
    n_record_seq bigint generated always as identity,
    c_role_id varchar(64) not null,
    c_role_code varchar(64) not null,
    c_role_name varchar(128) not null,
    j_data_scope jsonb not null default '{}'::jsonb,
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_role_id),
    unique (c_role_code)
);

create table if not exists t_mst_customer_customer (
    n_record_seq bigint generated always as identity,
    c_customer_id varchar(64) not null,
    c_customer_code varchar(128) not null,
    c_customer_name varchar(255) not null,
    c_customer_grade varchar(8) default 'C',
    d_grade_effective_time timestamptz,
    d_grade_expire_time timestamptz,
    c_source_system varchar(32) not null default 'ERP',
    d_source_update_time timestamptz,
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_customer_id),
    unique (c_customer_code)
);

create table if not exists t_mst_product_product (
    n_record_seq bigint generated always as identity,
    c_product_id varchar(64) not null,
    c_product_code varchar(128) not null,
    c_product_name varchar(255) not null,
    c_product_version varchar(64),
    c_material_code varchar(128),
    c_specification varchar(255),
    c_unit varchar(32) not null,
    j_bom_data jsonb not null default '{}'::jsonb,
    c_source_system varchar(32) not null default 'ERP',
    d_source_update_time timestamptz,
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_product_id),
    unique (c_product_code, c_product_version)
);

create table if not exists t_mst_route_process_route (
    n_record_seq bigint generated always as identity,
    c_route_id varchar(64) not null,
    c_route_code varchar(128) not null,
    c_route_version varchar(64) not null,
    c_product_id varchar(64) not null,
    c_route_status varchar(32) not null default 'active',
    j_route_data jsonb not null default '{}'::jsonb,
    d_effective_time timestamptz,
    d_expire_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_route_id),
    unique (c_route_code, c_route_version)
);

create table if not exists t_mst_route_process (
    n_record_seq bigint generated always as identity,
    c_process_id varchar(64) not null,
    c_route_id varchar(64) not null,
    c_process_code varchar(128) not null,
    c_process_name varchar(255) not null,
    n_sequence_no integer not null,
    b_required boolean not null default true,
    c_process_type varchar(64),
    n_standard_duration numeric(18,6),
    c_duration_unit varchar(32) not null default 'minute',
    j_process_constraints jsonb not null default '{}'::jsonb,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_process_id),
    unique (c_route_id, n_sequence_no)
);

create table if not exists t_res_base_resource (
    n_record_seq bigint generated always as identity,
    c_resource_id varchar(64) not null,
    c_resource_code varchar(128) not null,
    c_resource_name varchar(255) not null,
    c_workshop_code varchar(128),
    c_resource_type varchar(32) not null default 'equipment',
    j_capability_data jsonb not null default '{}'::jsonb,
    c_resource_status varchar(32) not null default 'available',
    d_source_update_time timestamptz,
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_resource_id),
    unique (c_resource_code)
);

create table if not exists t_res_calendar_work_calendar (
    n_record_seq bigint generated always as identity,
    c_calendar_id varchar(64) not null,
    c_workshop_code varchar(128) not null,
    d_calendar_date date not null,
    j_work_periods jsonb not null default '[]'::jsonb,
    b_working_day boolean not null default true,
    j_exception_data jsonb not null default '{}'::jsonb,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_calendar_id),
    unique (c_workshop_code, d_calendar_date)
);

create table if not exists t_mst_tooling_resource (
    c_tool_id varchar(64) primary key,
    c_tool_code varchar(128) not null unique,
    c_tool_name varchar(255) not null,
    c_tool_type varchar(128),
    c_specification varchar(255),
    c_workshop_code varchar(128),
    c_location varchar(128),
    c_tool_status varchar(64) default 'available',
    n_total_quantity numeric default 0,
    n_available_quantity numeric default 0,
    n_changeover_minutes numeric default 0,
    j_processes jsonb default '[]'::jsonb,
    j_extra_data jsonb default '{}'::jsonb,
    b_enabled boolean default true,
    d_create_time timestamptz default now(),
    d_update_time timestamptz default now()
);

create table if not exists t_res_shift_template (
    c_shift_id varchar(64) primary key,
    c_shift_name varchar(255) not null,
    c_scope varchar(128) not null,
    j_shifts jsonb not null default '[]'::jsonb,
    j_device_overtime jsonb not null default '[]'::jsonb,
    n_hours numeric default 0,
    b_overnight boolean default false,
    d_effective_date date,
    b_active boolean default true,
    d_create_time timestamptz default now(),
    d_update_time timestamptz default now()
);
create table if not exists t_res_shutdown_plan (
    c_shutdown_id varchar(64) primary key,
    c_workshop_code varchar(128) not null,
    d_start_time timestamptz not null,
    d_end_time timestamptz not null,
    c_shift_scope varchar(128),
    c_reason varchar(500),
    c_status varchar(64) default 'pending',
    j_extra_data jsonb default '{}'::jsonb,
    d_create_time timestamptz default now(),
    d_update_time timestamptz default now()
);

create table if not exists t_ord_base_production_order (
    n_record_seq bigint generated always as identity,
    c_order_id varchar(64) not null,
    c_order_no varchar(128) not null,
    c_order_line_no varchar(64),
    c_customer_id varchar(64) not null,
    c_product_id varchar(64) not null,
    n_order_quantity numeric(18,6) not null,
    c_quantity_unit varchar(32) not null,
    d_order_time timestamptz,
    d_customer_due_time timestamptz,
    d_erp_plan_start_time timestamptz,
    d_erp_plan_finish_time timestamptz,
    c_erp_bill_type_code varchar(64),
    c_erp_bill_type_name varchar(128),
    c_order_status varchar(32) not null default 'pending_schedule',
    c_customer_grade_snapshot varchar(8) default 'C',
    c_material_ready_status varchar(32) not null default 'UNKNOWN',
    b_locked boolean not null default false,
    c_source_system varchar(32) not null default 'ERP',
    d_source_update_time timestamptz,
    n_expected_version bigint not null default 1,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_order_id),
    unique (c_order_no, c_order_line_no)
);

create table if not exists t_ord_route_order_process (
    n_record_seq bigint generated always as identity,
    c_order_process_id varchar(64) not null,
    c_order_id varchar(64) not null,
    c_route_id varchar(64) not null,
    c_process_id varchar(64) not null,
    n_sequence_no integer not null,
    c_process_status varchar(32) not null default 'pending',
    n_planned_quantity numeric(18,6),
    n_completed_quantity numeric(18,6) not null default 0,
    d_earliest_start_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_order_process_id)
);
create unique index if not exists ux_order_process_active_sequence
    on t_ord_route_order_process(c_order_id,n_sequence_no) where c_process_status <> 'superseded';

create table if not exists t_cfg_rule_schedule_rule_version (
    n_record_seq bigint generated always as identity,
    c_rule_version_id varchar(64) not null,
    c_rule_version_no varchar(64) not null,
    c_rule_status varchar(32) not null default 'draft',
    j_rule_snapshot jsonb not null default '{}'::jsonb,
    c_created_by varchar(64) not null,
    d_published_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_rule_version_id),
    unique (c_rule_version_no)
);

create table if not exists t_aps_version_schedule_version (
    n_record_seq bigint generated always as identity,
    c_schedule_version_id varchar(64) not null,
    c_schedule_version_no varchar(64) not null,
    c_schedule_version_type varchar(32) not null,
    c_schedule_status varchar(32) not null default 'candidate',
    c_rule_version_id varchar(64) not null,
    c_data_baseline_id varchar(64) not null,
    c_algorithm_run_id varchar(64),
    c_created_by varchar(64) not null,
    d_adopted_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_schedule_version_id),
    unique (c_schedule_version_no)
);

create table if not exists t_aps_task_schedule_task (
    n_record_seq bigint generated always as identity,
    c_task_id varchar(64) not null,
    c_schedule_version_id varchar(64) not null,
    c_order_id varchar(64) not null,
    c_order_process_id varchar(64) not null,
    c_resource_id varchar(64),
    d_plan_start_time timestamptz,
    d_plan_end_time timestamptz,
    n_plan_quantity numeric(18,6),
    c_task_status varchar(32) not null default 'planned',
    c_freeze_reason varchar(64),
    b_frozen boolean not null default false,
    n_expected_version bigint not null default 1,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_task_id)
);

create table if not exists t_aud_log_operation_log (
    n_record_seq bigint generated always as identity,
    c_log_id varchar(64) not null,
    c_operator_id varchar(64),
    c_action_code varchar(128) not null,
    c_business_type varchar(64) not null,
    c_business_id varchar(64),
    j_before_data jsonb,
    j_after_data jsonb,
    c_result_status varchar(32) not null,
    c_failure_reason text,
    d_create_time timestamptz not null default now(),
    unique (c_log_id)
);

create table if not exists t_int_log_interface_log (
    n_record_seq bigint generated always as identity,
    c_log_id varchar(64) not null,
    c_interface_no varchar(64) not null,
    c_direction varchar(16) not null,
    c_idempotency_key varchar(255),
    c_business_batch_id varchar(64),
    c_request_status varchar(32) not null,
    n_http_status integer,
    n_retry_count integer not null default 0,
    j_request_summary jsonb,
    j_response_summary jsonb,
    c_error_code varchar(64),
    c_error_message text,
    d_request_time timestamptz not null default now(),
    d_response_time timestamptz,
    unique (c_log_id),
    unique (c_interface_no, c_idempotency_key)
);

create index if not exists idx_u_t_ord_order_status on t_ord_base_production_order (c_order_status);
create index if not exists idx_u_t_ord_due_time on t_ord_base_production_order (d_customer_due_time);
create index if not exists idx_u_t_task_version_resource on t_aps_task_schedule_task (c_schedule_version_id, c_resource_id, d_plan_start_time);
create index if not exists idx_u_t_aud_business on t_aud_log_operation_log (c_business_type, c_business_id, d_create_time);
create index if not exists idx_u_t_int_interface_status on t_int_log_interface_log (c_interface_no, c_request_status, d_request_time);
create table if not exists t_aps_outsource_task (
 c_task_id varchar(64) primary key, c_order_id varchar(64) not null, c_product varchar(255), c_specification varchar(255), c_process varchar(255) not null,
 n_quantity numeric(18,6) not null default 0, n_self_quantity numeric(18,6) default 0, c_supplier varchar(255), n_lead_time_days numeric(12,3) default 0,
 c_task_status varchar(32) not null default '待确认', n_returned_quantity numeric(18,6) default 0, d_confirmed_time timestamptz, d_returned_time timestamptz,
 j_extra_data jsonb default '{}'::jsonb, d_create_time timestamptz default now(), d_update_time timestamptz default now(), unique(c_order_id,c_process)
);
create table if not exists t_mst_material_inventory (
 c_material_id varchar(64) primary key, c_material_code varchar(128) not null unique, c_material_name varchar(255), n_available_quantity numeric(18,6) not null default 0, c_unit varchar(32) not null default '件', d_source_update_time timestamptz, d_create_time timestamptz default now(), d_update_time timestamptz default now()
);
