-- A real, auditable tooling → process relation.  The legacy j_processes JSON
-- remains as a compatibility fallback for old imports, while new bindings are
-- stored as rows and can be synchronized from K3 or maintained in APS.
create table if not exists t_mst_tooling_process_binding (
    c_binding_id varchar(64) primary key,
    c_tool_id varchar(64) not null references t_mst_tooling_resource(c_tool_id),
    c_process_id varchar(64),
    c_process_code varchar(128) not null,
    c_process_name varchar(255),
    c_binding_status varchar(32) not null default 'active',
    c_source varchar(32) not null default 'APS_MANUAL',
    d_source_update_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_tool_id, c_process_code)
);
alter table t_mst_tooling_process_binding add column if not exists c_process_id varchar(64);
alter table t_mst_tooling_process_binding add column if not exists c_binding_status varchar(32) not null default 'active';
alter table t_mst_tooling_process_binding add column if not exists c_source varchar(32) not null default 'APS_MANUAL';
alter table t_mst_tooling_process_binding add column if not exists d_source_update_time timestamptz;
alter table t_mst_tooling_process_binding add column if not exists c_created_by varchar(64);
create index if not exists ix_tooling_process_binding_process on t_mst_tooling_process_binding(c_process_code);
