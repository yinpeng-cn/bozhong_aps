-- 产品×工序×设备调试时间表
-- 调试时间是 APS 实施主数据，由用户维护；不经过 ERP/K3 同步。
create table if not exists t_mst_device_debug_time (
    c_debug_time_id varchar(64) primary key,
    c_product_id varchar(64) not null,
    c_process_code varchar(128) not null,
    c_process_id varchar(64),
    c_resource_code varchar(128),
    n_debug_minutes numeric(18,6) not null default 0,
    c_status varchar(32) not null default 'enabled',
    d_effective_time timestamptz,
    c_note varchar(500),
    c_source varchar(32) not null default 'APS_MANUAL',
    c_created_by varchar(64),
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz not null default now(),
    constraint ck_device_debug_minutes_nonnegative check (n_debug_minutes >= 0),
    constraint ck_device_debug_status check (c_status in ('enabled','disabled'))
);
create unique index if not exists uq_device_debug_business
    on t_mst_device_debug_time(c_product_id,c_process_code,coalesce(c_resource_code,''));
create index if not exists ix_device_debug_lookup
    on t_mst_device_debug_time(c_product_id,c_process_code,c_resource_code,c_status);
