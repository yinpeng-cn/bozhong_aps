-- 协议级事实完整性：BOM 来源/版本、MES 回执边界和任务状态保护。
alter table t_mst_product_product add column if not exists c_bom_version varchar(64);
alter table t_mst_product_product add column if not exists d_bom_effective_time timestamptz;
alter table t_mst_product_product add column if not exists c_bom_source_batch_id varchar(128);
alter table t_aps_task_schedule_task add column if not exists c_source_batch_id varchar(128);
do $$ begin
  if not exists (select 1 from pg_constraint where conname='ck_schedule_task_time_order') then
    alter table t_aps_task_schedule_task add constraint ck_schedule_task_time_order
      check (d_plan_start_time is null or d_plan_end_time is null or d_plan_start_time < d_plan_end_time);
  end if;
  if not exists (select 1 from pg_constraint where conname='ck_schedule_task_quantity_positive') then
    alter table t_aps_task_schedule_task add constraint ck_schedule_task_quantity_positive
      check (n_plan_quantity is null or n_plan_quantity > 0);
  end if;
end $$;
create table if not exists t_int_mes_receipt_fact (
    c_receipt_id varchar(128) primary key,
    c_schedule_version_id varchar(64) not null,
    c_batch_id varchar(128) not null,
    c_task_id varchar(64) not null,
    c_status varchar(32) not null,
    c_external_task_id varchar(128),
    n_http_status integer,
    c_reason varchar(500),
    c_idempotency_key varchar(255) not null,
    d_receipt_time timestamptz,
    d_source_update_time timestamptz,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz not null default now(),
    unique (c_schedule_version_id,c_batch_id,c_task_id),
    unique (c_idempotency_key)
);
create index if not exists ix_mes_receipt_task on t_int_mes_receipt_fact(c_schedule_version_id,c_task_id,d_receipt_time desc);
