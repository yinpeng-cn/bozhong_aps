begin;

create or replace view v_aps_effective_schedule_task as
select t.* from t_aps_task_schedule_task t
join t_ord_base_production_order o using(c_order_id)
join t_aps_version_schedule_version v using(c_schedule_version_id)
where t.c_task_status <> 'cancelled'
  and o.c_order_status not in ('completed','cancelled','source_excluded')
  and coalesce(o.j_route_snapshot->>'erpBusinessStatus','') not in ('完工','已完工','结案','结算')
  and (o.d_plan_released_at is null or v.d_create_time > o.d_plan_released_at);

commit;
