-- Remove local demo/replay/test fixtures from the development database.
-- Keep K3/Node-RED synchronized business records (numeric K3 product/order ids).
BEGIN;

CREATE TEMP TABLE demo_orders ON COMMIT DROP AS
SELECT c_order_id
FROM t_ord_base_production_order
WHERE c_order_no !~ '^(BZ|KR)[0-9]';

CREATE TEMP TABLE demo_tasks ON COMMIT DROP AS
SELECT c_task_id,c_schedule_version_id,c_order_id
FROM t_aps_task_schedule_task
WHERE c_order_id IN (SELECT c_order_id FROM demo_orders);

CREATE TEMP TABLE demo_versions ON COMMIT DROP AS
SELECT DISTINCT c_schedule_version_id FROM demo_tasks;

-- Execution, MES, risk, promise and outsourcing rows tied to demo orders/tasks.
DELETE FROM t_mes_actual_execution WHERE c_task_id IN (SELECT c_task_id FROM demo_tasks) OR c_order_id IN (SELECT c_order_id FROM demo_orders);
DELETE FROM t_int_mes_receipt_fact WHERE c_task_id IN (SELECT c_task_id FROM demo_tasks) OR c_schedule_version_id IN (SELECT c_schedule_version_id FROM demo_versions);
DELETE FROM t_int_mes_dispatch_task WHERE c_task_id IN (SELECT c_task_id FROM demo_tasks) OR c_schedule_version_id IN (SELECT c_schedule_version_id FROM demo_versions);
DELETE FROM t_int_mes_compensation_task WHERE c_schedule_version_id IN (SELECT c_schedule_version_id FROM demo_versions);
DELETE FROM t_aps_outsource_task WHERE c_task_id IN (SELECT c_task_id FROM demo_tasks) OR c_order_id IN (SELECT c_order_id FROM demo_orders);
DELETE FROM t_aps_risk_schedule_risk WHERE c_task_id IN (SELECT c_task_id FROM demo_tasks) OR c_order_id IN (SELECT c_order_id FROM demo_orders) OR c_schedule_version_id IN (SELECT c_schedule_version_id FROM demo_versions);
DELETE FROM t_aps_eval_promise_evaluation WHERE c_order_id IN (SELECT c_order_id FROM demo_orders);
DELETE FROM t_aps_task_schedule_task WHERE c_task_id IN (SELECT c_task_id FROM demo_tasks);
DELETE FROM t_aps_run_algorithm_run WHERE c_schedule_version_id IN (SELECT c_schedule_version_id FROM demo_versions);
DELETE FROM t_aps_version_schedule_version WHERE c_schedule_version_id IN (SELECT c_schedule_version_id FROM demo_versions);

-- Remove empty test-generated schedule snapshots as well.
DELETE FROM t_aps_run_algorithm_run
WHERE c_schedule_version_id IN (
  SELECT v.c_schedule_version_id FROM t_aps_version_schedule_version v
  WHERE v.c_schedule_version_no ~ '^(CAND|ADJ|ROLL|RBK|PAUSE|RESUME)-'
    AND NOT EXISTS (SELECT 1 FROM t_aps_task_schedule_task t WHERE t.c_schedule_version_id=v.c_schedule_version_id)
);
DELETE FROM t_aps_version_schedule_version v
WHERE v.c_schedule_version_no ~ '^(CAND|ADJ|ROLL|RBK|PAUSE|RESUME)-'
  AND NOT EXISTS (SELECT 1 FROM t_aps_task_schedule_task t WHERE t.c_schedule_version_id=v.c_schedule_version_id);

DELETE FROM t_ord_material_readiness_detail WHERE c_order_id IN (SELECT c_order_id FROM demo_orders);
DELETE FROM t_ord_route_order_process WHERE c_order_id IN (SELECT c_order_id FROM demo_orders);
DELETE FROM t_ord_base_production_order WHERE c_order_id IN (SELECT c_order_id FROM demo_orders);

-- Remove demo/replay master data while retaining K3 numeric products and routes.
CREATE TEMP TABLE demo_products ON COMMIT DROP AS
SELECT c_product_id FROM t_mst_product_product
WHERE c_product_id !~ '^[0-9]';
DELETE FROM t_mst_product_bom_version WHERE c_product_id IN (SELECT c_product_id FROM demo_products);
DELETE FROM t_mst_route_process_route WHERE c_product_id IN (SELECT c_product_id FROM demo_products) OR c_route_id ~ '^(RT-|ROUTE-)';
DELETE FROM t_mst_route_process WHERE c_route_id !~ '^[0-9]' OR c_process_id ~ '^(OP-|PROC-|process-)';
DELETE FROM t_mst_product_product WHERE c_product_id IN (SELECT c_product_id FROM demo_products);

DELETE FROM t_mst_customer_customer WHERE c_customer_id <> 'K3-DEFAULT';
DELETE FROM t_mst_material_inventory WHERE c_material_id !~ '^[0-9]';

-- Resources and local test process bindings.
DELETE FROM t_res_process_binding WHERE c_resource_id IN (SELECT c_resource_id FROM t_res_base_resource WHERE c_resource_code ~ '^(R-|RES-|SIM-)') OR c_process_id IN (SELECT c_process_id FROM t_mst_local_process WHERE c_process_id ~ '^(OP-|PROC-|process-)');
DELETE FROM t_mst_device_debug_time WHERE c_resource_code ~ '^(R-|RES-|SIM-)';
DELETE FROM t_res_base_resource WHERE c_resource_code ~ '^(R-|RES-|SIM-)';
DELETE FROM t_mst_local_process WHERE c_process_id ~ '^(OP-|PROC-|process-)' OR c_process_code IN ('P1','P2','PRINT','FORMING','LAMINATION');
DELETE FROM t_res_work_area WHERE c_work_area_id ~ '^(SIM-|AREA-|WA-|RES-)';

-- Tooling fixtures.
DELETE FROM t_mst_tooling_process_binding WHERE c_tool_id IN (SELECT c_tool_id FROM t_mst_tooling_resource WHERE c_tool_code ~ '^(SIM-|T-MATRIX-)');
DELETE FROM t_mst_tooling_unavailability WHERE c_tool_id IN (SELECT c_tool_id FROM t_mst_tooling_resource WHERE c_tool_code ~ '^(SIM-|T-MATRIX-)');
DELETE FROM t_mst_tooling_instance WHERE c_resource_code ~ '^(SIM-|T-MATRIX-)' OR c_tool_id ~ '^(SIM-|T-MATRIX-)';
DELETE FROM t_mst_tooling_changeover_matrix WHERE c_from_tool_instance ~ '^(SIM-|T-MATRIX-)' OR c_to_tool_instance ~ '^(SIM-|T-MATRIX-)' OR c_from_product ~ '^(SIM-|P-MATRIX-)' OR c_to_product ~ '^(SIM-|P-MATRIX-)';
DELETE FROM t_mst_tooling_joint_plan WHERE c_joint_plan_id ~ '^(SIM-|TEST-|MATRIX-)';
DELETE FROM t_mst_tooling_resource WHERE c_tool_code ~ '^(SIM-|T-MATRIX-)';

-- Calendar fixtures and simulated shift/stop templates.
DELETE FROM t_res_calendar_work_calendar WHERE c_calendar_id ~ '^(TEST-|SIM-|CAL-REPLAY|CAL-NONEMPTY)';
DELETE FROM t_res_shift_template WHERE c_shift_id <> 'K3-SHIFT-40339';
DELETE FROM t_res_shutdown_plan;

-- Remove interface/audit rows whose payload is an explicit fixture, keeping K3 sync history.
DELETE FROM t_int_log_interface_log
WHERE c_business_batch_id ~ '^(SIM-|TEST-|ADJUST-|ROLLING-|LOCAL-|MATRIX-|IDEMP-|REPLAY-)'
   OR coalesce(j_request_summary::text,'') ~* '(SIM-|TEST-|ADJUST-|ROLLING-|REPLAY-|MATRIX-)';
DELETE FROM t_aud_log_operation_log
WHERE coalesce(c_business_id,'') ~ '^(SIM-|TEST-|ADJUST-|ROLLING-|AUDIT-|O-UNKNOWN-|O-REPLAY-)'
   OR coalesce(j_before_data::text,'') ~* '(SIM-|ADJUST-|TEST-|REPLAY-)'
   OR coalesce(j_after_data::text,'') ~* '(SIM-|ADJUST-|TEST-|REPLAY-)';

COMMIT;
