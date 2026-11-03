-- 计划池维护字段：顺序与急单标识。无主外键，历史审计由应用层保存。
alter table t_ord_base_production_order add column if not exists n_plan_sequence integer;
alter table t_ord_base_production_order add column if not exists b_urgent boolean not null default false;
