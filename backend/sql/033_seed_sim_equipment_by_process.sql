-- 本地 APS 设备适配测试数据：每个真实路线工序提供一台候选设备。
-- 设备由 APS 本地维护，不走 Node-RED；使用 SIM- 前缀便于测试完成后清理。
delete from t_res_process_binding
where c_resource_id in (
  select c_resource_id from t_res_base_resource
  where c_resource_code like 'SIM-EQ-%'
);
delete from t_res_base_resource
where c_resource_code like 'SIM-EQ-%';

do $$
declare
  proc record;
  resource_code text;
begin
  for proc in
    select c_process_id,c_process_code,c_process_name
    from t_mst_local_process
    where c_status='active'
    order by c_process_code
  loop
    resource_code := 'SIM-EQ-' || proc.c_process_code;
    insert into t_res_base_resource
      (c_resource_id,c_resource_code,c_resource_name,c_workshop_code,
       c_resource_type,j_capability_data,c_resource_status,b_enabled)
    values
      (resource_code,resource_code,proc.c_process_name || '设备',
       '前道车间','equipment',
       jsonb_build_object('sourceSystem','APS_SIM','simulated',true,
         'process',jsonb_build_array(proc.c_process_name),
         'processCodes',jsonb_build_array(proc.c_process_code),
         'range','通用','capacity','1000件/小时','changeover',0,
         'concurrentAllowed',true),
       'available',true)
    on conflict(c_resource_id) do update set
      c_resource_code=excluded.c_resource_code,
      c_resource_name=excluded.c_resource_name,
      c_workshop_code=excluded.c_workshop_code,
      j_capability_data=excluded.j_capability_data,
      c_resource_status='available',
      b_enabled=true,
      d_update_time=now();
    insert into t_res_process_binding
      (c_binding_id,c_resource_id,c_process_id,n_priority,c_created_by)
    values
      ('SIM-EQ-BIND-' || proc.c_process_code,resource_code,
       proc.c_process_id,1,'SYSTEM')
    on conflict(c_resource_id,c_process_id) do update set
      c_status='active',n_priority=1,d_update_time=now();
  end loop;
end $$;
