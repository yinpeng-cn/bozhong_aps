-- BOM 明细级版本与停用历史，保留现场增量删除/停用的可追溯证据。
create table if not exists t_mst_product_bom_version (
    c_bom_snapshot_id varchar(128) primary key,
    c_product_id varchar(64) not null,
    c_bom_version varchar(64),
    c_source_batch_id varchar(128),
    c_bom_status varchar(32) not null default 'active',
    d_effective_time timestamptz,
    d_expire_time timestamptz,
    d_source_update_time timestamptz,
    j_bom_data jsonb not null default '{}'::jsonb,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz not null default now(),
    unique (c_product_id,c_bom_version,d_source_update_time)
);
create index if not exists ix_bom_snapshot_product_time on t_mst_product_bom_version(c_product_id,d_source_update_time desc);
