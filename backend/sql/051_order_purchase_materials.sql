begin;
alter table t_ord_base_production_order
    add column if not exists j_purchase_materials jsonb,
    add column if not exists b_material_exception_active boolean not null default false;

-- Match purchase_readiness: expected quantities only cover the remaining
-- shortage while their arrival times are in the future.
create or replace function aps_future_purchase_eta(materials jsonb, as_of timestamptz)
returns timestamptz language sql stable as $$
    with material_eta as (
        select needed.qty as shortage, (
            select min(coverage.arrival)
            from (
                select p."arrivalTime" as arrival,
                    sum(greatest(0, p."expectedQuantity"-p."availableQuantity"))
                        over (order by p."arrivalTime") as covered
                from jsonb_to_recordset(m.item->'purchases') as p(
                    "arrivalTime" timestamptz, "expectedQuantity" numeric, "availableQuantity" numeric)
                where p."arrivalTime" > as_of
            ) coverage where coverage.covered >= needed.qty
        ) as arrival
        from jsonb_array_elements(materials) m(item)
        cross join lateral (
            select (m.item->>'requiredQuantity')::numeric - coalesce(sum(p."availableQuantity"),0) as qty
            from jsonb_to_recordset(m.item->'purchases') as p("availableQuantity" numeric)
        ) needed
        where needed.qty > 0
    )
    select case when count(arrival)=count(*) then max(arrival) end from material_eta
$$;

-- Existing releases recorded the operator's decision in the audit log.
with latest as (
    select distinct on (c_business_id) c_business_id, j_after_data->>'enabled' as enabled
    from t_aud_log_operation_log
    where c_action_code='MATERIAL_EXCEPTION' and c_business_type='production_order' and c_result_status='success'
    order by c_business_id,d_create_time desc,n_record_seq desc
)
update t_ord_base_production_order o set b_material_exception_active=true
from latest where latest.c_business_id=o.c_order_id and latest.enabled='true'
    and o.c_material_ready_status in ('READY','齐套','已齐套') and not o.b_material_exception_active;
commit;
