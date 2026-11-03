alter table t_mst_product_product add column if not exists c_product_category varchar(128);
alter table t_ord_base_production_order add column if not exists c_sales_order_no varchar(128);
alter table t_ord_base_production_order add column if not exists c_order_remark varchar(500);
alter table t_ord_base_production_order add column if not exists c_order_type varchar(64) not null default '普通订单';
