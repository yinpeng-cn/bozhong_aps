-- 源端移除只影响计划池可见性，保留订单执行状态及全部排程/实绩关联。
alter table t_ord_base_production_order
    add column if not exists b_source_excluded boolean not null default false;
update t_ord_base_production_order set b_source_excluded=true
    where c_order_status='source_excluded' and not b_source_excluded;

-- NULL 的旧候选仍可预览，但必须重新预排后才能采纳，不能猜测历史基线。
alter table t_aps_version_schedule_version
    add column if not exists j_adoption_baseline jsonb;
