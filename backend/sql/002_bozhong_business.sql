-- 博众 APS 业务运行表
create table if not exists t_aps_run_algorithm_run (
    n_record_seq bigint generated always as identity,
    c_algorithm_run_id varchar(64) not null,
    c_run_type varchar(32) not null,
    c_schedule_version_id varchar(64),
    c_data_baseline_id varchar(64) not null,
    c_rule_version_id varchar(64) not null,
    c_algorithm_mode varchar(32) not null,
    c_solver_status varchar(32) not null default 'not_started',
    n_solve_time_ms bigint,
    n_objective_value numeric(24,6),
    j_input_summary jsonb not null default '{}'::jsonb,
    j_output_summary jsonb not null default '{}'::jsonb,
    j_conflict_summary jsonb not null default '{}'::jsonb,
    c_created_by varchar(64) not null,
    d_start_time timestamptz,
    d_end_time timestamptz,
    d_create_time timestamptz not null default now(),
    unique (c_algorithm_run_id)
);

create table if not exists t_aps_eval_promise_evaluation (
    n_record_seq bigint generated always as identity,
    c_evaluation_id varchar(64) not null,
    c_order_id varchar(64),
    c_evaluation_status varchar(32) not null default 'pending',
    c_conclusion_code varchar(32),
    c_rule_version_id varchar(64),
    c_data_baseline_id varchar(64),
    d_earliest_start_time timestamptz,
    d_estimated_finish_time timestamptz,
    n_delay_days numeric(12,3),
    j_reason_summary jsonb not null default '{}'::jsonb,
    j_input_snapshot jsonb not null default '{}'::jsonb,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_evaluation_id)
);

create table if not exists t_aps_risk_schedule_risk (
    n_record_seq bigint generated always as identity,
    c_risk_id varchar(64) not null,
    c_schedule_version_id varchar(64) not null,
    c_order_id varchar(64),
    c_order_process_id varchar(64),
    c_task_id varchar(64),
    c_risk_level varchar(16) not null,
    c_risk_type varchar(32) not null,
    c_reason_code varchar(64) not null,
    c_risk_status varchar(32) not null default 'open',
    j_impact_data jsonb not null default '{}'::jsonb,
    c_owner_id varchar(64),
    d_closed_time timestamptz,
    d_create_time timestamptz not null default now(),
    unique (c_risk_id)
);

create table if not exists t_mes_actual_execution (
    n_record_seq bigint generated always as identity,
    c_event_id varchar(128) not null,
    c_task_id varchar(64),
    c_order_id varchar(64),
    c_order_process_id varchar(64),
    c_event_type varchar(32) not null,
    n_report_quantity numeric(18,6),
    d_event_time timestamptz not null,
    c_equipment_status varchar(32),
    j_event_data jsonb not null default '{}'::jsonb,
    c_idempotency_key varchar(255) not null,
    d_create_time timestamptz not null default now(),
    unique (c_event_id),
    unique (c_idempotency_key)
);

create index if not exists idx_t_aps_risk_version_status on t_aps_risk_schedule_risk (c_schedule_version_id, c_risk_status);
create index if not exists idx_t_aps_eval_order on t_aps_eval_promise_evaluation (c_order_id, d_create_time);
create index if not exists idx_t_mes_actual_task_time on t_mes_actual_execution (c_task_id, d_event_time);
ALTER TABLE t_aps_eval_promise_evaluation ADD COLUMN IF NOT EXISTS c_archive_status varchar(32);
ALTER TABLE t_aps_eval_promise_evaluation ADD COLUMN IF NOT EXISTS c_linked_order varchar(128);
ALTER TABLE t_aps_eval_promise_evaluation ADD COLUMN IF NOT EXISTS c_close_reason varchar(255);
