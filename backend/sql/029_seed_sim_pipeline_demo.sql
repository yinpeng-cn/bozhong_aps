-- 临时演示链路基础数据。所有记录均使用 SIM- 前缀，查看后执行 028 清理。
begin;
insert into t_mst_product_product
  (c_product_id,c_product_code,c_product_name,c_product_version,c_specification,c_unit,j_bom_data,c_source_system,c_bom_version,d_bom_effective_time)
values
  ('SIM-PRODUCT-001','SIM-PRODUCT-001','SIM演示产品','V1','100 × 200 × 50','件',
   '{"items":[{"materialId":"SIM-MATERIAL-001","materialCode":"SIM-MATERIAL-001","materialName":"SIM演示材料","requiredQuantity":1,"unit":"件"}]}',
   'APS_SIMULATION','SIM-BOM-V1',now());
insert into t_mst_material_inventory
  (c_material_id,c_material_code,c_material_name,n_available_quantity,c_unit,d_source_update_time)
values ('SIM-MATERIAL-001','SIM-MATERIAL-001','SIM演示材料',100000,'件',now());
insert into t_mst_route_process_route
  (c_route_id,c_route_code,c_route_version,c_product_id,c_route_status,j_route_data,d_effective_time)
values ('SIM-ROUTE-001','SIM-ROUTE-001','V1','SIM-PRODUCT-001','active',
        '{"name":"SIM演示路线","structure":[{"processId":"SIM-PROCESS-001","processCode":"SIM-PROCESS-001","processName":"SIM演示工序","standardDuration":30,"constraints":{"toolIds":["SIM-TOOL-001"]}}]}',now());
insert into t_mst_route_process
  (c_process_id,c_route_id,c_process_code,c_process_name,n_sequence_no,b_required,c_process_type,n_standard_duration,c_duration_unit,j_process_constraints)
values ('SIM-PROCESS-001','SIM-ROUTE-001','SIM-PROCESS-001','SIM演示工序',1,true,'生产',30,'minute','{"toolIds":["SIM-TOOL-001"]}');
insert into t_mst_local_process
  (c_process_id,c_process_code,c_process_name,c_process_type,c_description,c_created_by)
values ('SIM-LOCAL-PROCESS-001','SIM-PROCESS-001','SIM演示工序','生产','临时演示工序','SYSTEM');
insert into t_res_base_resource
  (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,c_resource_type,j_capability_data,c_resource_status,b_enabled,d_source_update_time,c_timezone)
values ('SIM-RESOURCE-001','SIM-RESOURCE-001','SIM演示设备','前道车间','equipment',
        '{"processCodes":["SIM-PROCESS-001"],"sourceSystem":"SIM模拟数据"}','available',true,now(),'Asia/Shanghai');
insert into t_res_process_binding
  (c_binding_id,c_resource_id,c_process_id,n_priority,c_status,c_created_by)
values ('SIM-RESOURCE-BINDING-001','SIM-RESOURCE-001','SIM-LOCAL-PROCESS-001',1,'active','SYSTEM');
insert into t_mst_tooling_resource
  (c_tool_id,c_tool_code,c_tool_name,c_tool_type,c_specification,c_workshop_code,c_location,c_tool_status,n_total_quantity,n_available_quantity,j_processes,j_extra_data,b_enabled)
values ('SIM-TOOL-001','SIM-TOOL-001','SIM演示工装','模具','SIM规格','前道车间','SIM演示区','available',1,1,'["SIM-PROCESS-001"]','{"sourceSystem":"SIM模拟数据"}',true);
insert into t_mst_tooling_instance
  (c_tool_instance_id,c_tool_id,c_instance_code,c_tool_status,c_workshop_code,c_resource_code,j_product_ids,j_process_codes,c_specification,d_calibration_due_time,d_source_update_time)
values ('SIM-TOOL-INSTANCE-001','SIM-TOOL-001','SIM-TOOL-INSTANCE-001','available','前道车间','SIM-RESOURCE-001','["SIM-PRODUCT-001"]','["SIM-PROCESS-001"]','SIM规格',now()+interval '365 days',now());
insert into t_mst_tooling_process_binding
  (c_binding_id,c_tool_id,c_process_code,c_process_name,c_status,c_created_by)
values ('SIM-TOOL-BINDING-001','SIM-TOOL-001','SIM-PROCESS-001','SIM演示工序','active','SYSTEM');
insert into t_res_calendar_work_calendar
  (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day,j_exception_data,d_source_update_time)
select 'SIM-CALENDAR-'||to_char(d,'YYYYMMDD'),'前道车间',d,
       '[{"start":"08:00","end":"12:00"},{"start":"13:00","end":"18:00"}]',true,'{}',now()
from generate_series(current_date,current_date+14,interval '1 day') as g(d)
where extract(isodow from d) between 1 and 5;
commit;
