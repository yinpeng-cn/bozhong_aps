-- Preserve the two K3 business times independently from import/source timestamps.
alter table t_ord_base_production_order add column if not exists d_erp_plan_start_time timestamptz;
alter table t_ord_base_production_order add column if not exists d_erp_plan_finish_time timestamptz;
alter table t_ord_base_production_order add column if not exists c_erp_bill_type_code varchar(64);
alter table t_ord_base_production_order add column if not exists c_erp_bill_type_name varchar(128);
comment on column t_ord_base_production_order.d_erp_plan_start_time is '金蝶生产订单 FPlanStartDate，业务时区 Asia/Shanghai';
comment on column t_ord_base_production_order.d_erp_plan_finish_time is '金蝶生产订单 FPlanFinishDate，客户交期取此值';
