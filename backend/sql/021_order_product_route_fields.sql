-- Product/route facts captured on the order so the plan pool, promise
-- evaluation and scheduler all use the same product-specific route.
alter table t_ord_base_production_order add column if not exists c_route_id varchar(64);
alter table t_ord_base_production_order add column if not exists c_route_code varchar(128);
alter table t_ord_base_production_order add column if not exists c_specification varchar(255);
alter table t_ord_base_production_order add column if not exists c_material_code varchar(128);
alter table t_ord_base_production_order add column if not exists j_route_snapshot jsonb not null default '{}'::jsonb;
create index if not exists idx_t_ord_product_route on t_ord_base_production_order(c_product_id,c_route_code);
