-- Remove remaining local test/demo fixtures without touching K3/Node-RED
-- synchronized production orders, products, customers or routes.
begin;

create temporary table remaining_test_orders on commit drop as
select c_order_id from t_ord_base_production_order
where c_order_id like 'O-REPLAY-%' or c_order_id like 'O-UNKNOWN-%'
   or c_order_no like 'O-REPLAY-%' or c_order_no like 'O-UNKNOWN-%';

delete from t_ord_material_readiness_detail
where c_order_id in (select c_order_id from remaining_test_orders);
delete from t_ord_material_readiness_detail
where c_order_id like 'O-REPLAY-%' or c_order_id like 'O-UNKNOWN-%';
delete from t_ord_route_order_process
where c_order_id in (select c_order_id from remaining_test_orders);
delete from t_ord_base_production_order
where c_order_id in (select c_order_id from remaining_test_orders);

delete from t_int_log_interface_log
where c_business_batch_id in ('UI-READY-TEST2')
   or c_idempotency_key in ('IF-ORD-001:UI-READY-TEST2');

delete from t_aud_log_operation_log
where coalesce(c_business_id,'') in ('C-UI-TEST','AREA-TEST','RES-AREA-1221978b')
   or coalesce(c_business_id,'') ~* '(^|[-_])(test|demo|sim|adjust|rolling|audit|unknown|replay)'
   or coalesce(j_before_data::text,'') ~* '(test|demo|sim-|界面测试|新区域|res-demo|p-test|c-test|area-test|res-area|ui-ready)'
   or coalesce(j_after_data::text,'') ~* '(test|demo|sim-|界面测试|新区域|res-demo|p-test|c-test|area-test|res-area|ui-ready)';

delete from t_res_process_binding
where c_resource_id in (select c_resource_id from t_res_base_resource where c_resource_id='RES-AREA-1221978b' or c_resource_code='RES-AREA-1221978b');
delete from t_res_base_resource where c_resource_id='RES-AREA-1221978b' or c_resource_code='RES-AREA-1221978b';
delete from t_res_work_area where c_work_area_id='AREA-TEST' or c_work_area_code='AREA-TEST';
delete from t_res_calendar_work_calendar where c_calendar_id like 'TEST-CAL-%';
delete from t_mst_customer_customer where c_customer_id='C-UI-TEST' or c_customer_code='C-UI-TEST';
delete from t_mst_route_process where c_route_id like 'RT-REPLAY-%' or c_process_id like 'OP-REPLAY-%' or c_process_code like 'PROC-REPLAY-%';
delete from t_mst_route_process_route where c_route_id like 'RT-REPLAY-%' or c_route_code like 'RT-REPLAY-%';
delete from t_mst_product_product where c_product_id like 'P-REPLAY-%' or c_product_code like 'P-REPLAY-%' or c_product_id like 'P-UNKNOWN-%' or c_product_code like 'P-UNKNOWN-%';
delete from t_res_calendar_work_calendar where c_calendar_id like 'CAL-REPLAY-%';

commit;
