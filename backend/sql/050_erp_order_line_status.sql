begin;
alter table t_ord_base_production_order
    add column if not exists c_erp_source_header text,
    add column if not exists c_erp_source_entry text,
    add column if not exists c_source_exclusion_reason text,
    add column if not exists d_plan_released_at timestamptz;

create unique index if not exists uq_aps_erp_order_line on t_ord_base_production_order
    (c_erp_source_header,c_erp_source_entry) where c_erp_source_entry is not null;

-- Preserve task, receipt and event snapshots when a source line leaves the plan.
update t_ord_base_production_order set
    c_order_status=case when j_route_snapshot->>'erpBusinessStatus' in ('完工','已完工') then 'completed' else 'source_excluded' end,
    b_source_excluded=true, d_plan_released_at=now()
where j_route_snapshot->>'erpBusinessStatus' in ('完工','已完工','结案','结算')
    and d_plan_released_at is null;

update t_ord_base_production_order
set j_route_snapshot=jsonb_set(j_route_snapshot,'{erpBusinessStatus}','"已完工"')
where j_route_snapshot->>'erpBusinessStatus'='完工';
update t_ord_base_production_order set c_source_exclusion_reason=j_route_snapshot->>'erpBusinessStatus'
where b_source_excluded and c_source_exclusion_reason is null
and j_route_snapshot->>'erpBusinessStatus' in ('已完工','结案','结算');

create table if not exists t_mst_product_schedule_route (
    c_product_id text primary key,
    c_route_id text not null references t_mst_route_process_route(c_route_id)
);

-- Keep historical task freezes. A legacy MES completion in the current plan is
-- still execution evidence, and cannot authorize a second dispatch.
update t_ord_base_production_order o set c_order_status='running'
where o.c_order_status='completed' and coalesce(o.j_route_snapshot->>'erpBusinessStatus','') in ('计划','计划确认','下达','开工')
and exists (select 1 from t_aps_task_schedule_task t join t_aps_version_schedule_version v using(c_schedule_version_id)
    where t.c_order_id=o.c_order_id and v.c_schedule_status='formal'
      and t.c_freeze_reason in ('报工剩余量不超过300，默认完成','累计报工已达到或超过任务计划数量','MES完成报工'));

-- Record the first release of each adopted version. Reopening the order must
-- not move the historic end of an already released machine interval.
create table if not exists t_aps_released_task_segment (
    c_task_id text primary key references t_aps_task_schedule_task(c_task_id),
    d_released_at timestamptz not null
);
insert into t_aps_released_task_segment
select t.c_task_id,o.d_plan_released_at from t_aps_task_schedule_task t
join t_aps_version_schedule_version v using(c_schedule_version_id)
join t_ord_base_production_order o using(c_order_id)
where v.c_schedule_status='formal' and t.c_task_status<>'cancelled'
and t.d_plan_start_time<o.d_plan_released_at and t.d_plan_end_time>o.d_plan_released_at
on conflict do nothing;

create or replace view v_aps_effective_schedule_task as
select t.* from t_aps_task_schedule_task t
join t_ord_base_production_order o using(c_order_id)
join t_aps_version_schedule_version v using(c_schedule_version_id)
where t.c_task_status <> 'cancelled' and o.c_order_status not in ('cancelled','source_excluded')
  and coalesce(o.j_route_snapshot->>'erpBusinessStatus','') not in ('完工','已完工','结案','结算')
  and (o.d_plan_released_at is null or v.d_create_time > o.d_plan_released_at);
commit;
