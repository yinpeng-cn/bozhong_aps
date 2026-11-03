-- 本地 APS 工装测试数据：每个真实路线工序生成两条工装。
-- 工装与设备由 APS 本地维护，不走 Node-RED；使用 SIM- 前缀便于测试完成后清理。
delete from t_mst_tooling_unavailability
where c_tool_id in (
  select c_tool_id from t_mst_tooling_resource
  where c_tool_code like 'SIM-%'
     or c_tool_code like 'T-MATRIX-%'
     or c_tool_code like 'T-NONEMPTY-%'
     or c_tool_code like 'TOOL-UI-%'
);
delete from t_mst_tooling_process_binding
where c_tool_id in (
  select c_tool_id from t_mst_tooling_resource
  where c_tool_code like 'SIM-%'
     or c_tool_code like 'T-MATRIX-%'
     or c_tool_code like 'T-NONEMPTY-%'
     or c_tool_code like 'TOOL-UI-%'
);
delete from t_mst_tooling_instance
where c_tool_id in (
  select c_tool_id from t_mst_tooling_resource
  where c_tool_code like 'SIM-%'
     or c_tool_code like 'T-MATRIX-%'
     or c_tool_code like 'T-NONEMPTY-%'
     or c_tool_code like 'TOOL-UI-%'
);
delete from t_mst_tooling_resource
where c_tool_code like 'SIM-%'
   or c_tool_code like 'T-MATRIX-%'
   or c_tool_code like 'T-NONEMPTY-%'
   or c_tool_code like 'TOOL-UI-%';

do $$
declare
  proc record;
  slot integer;
  tool_id text;
  tool_code text;
  tool_type text;
begin
  for proc in
    select c_process_id,c_process_code,c_process_name
    from t_mst_local_process
    where c_status='active'
    order by c_process_code
  loop
    if proc.c_process_name like '%印刷%' then
      tool_type := '印版';
    elsif proc.c_process_name like '%烫金%' or proc.c_process_name like '%烫素面银%' then
      tool_type := '烫金版';
    elsif proc.c_process_name like '%压痕%' or proc.c_process_name like '%压纹%'
       or proc.c_process_name like '%凹凸%' or proc.c_process_name like '%镂空%' then
      tool_type := '刀模';
    else
      tool_type := '通用工装';
    end if;
    for slot in 1..2 loop
      tool_code := 'SIM-TOOL-' || proc.c_process_code || '-' || lpad(slot::text,2,'0');
      tool_id := tool_code;
      insert into t_mst_tooling_resource
        (c_tool_id,c_tool_code,c_tool_name,c_tool_type,c_specification,
         c_workshop_code,c_location,c_tool_status,n_total_quantity,
         n_available_quantity,n_changeover_minutes,j_processes,j_extra_data)
      values
        (tool_id,tool_code,proc.c_process_name || '工装' || slot,tool_type,
         proc.c_process_code || ' · ' || proc.c_process_name || ' · 测试用',
         '前道车间','APS测试区','available',1,1,0,
         jsonb_build_array(proc.c_process_code),
         jsonb_build_object('sourceSystem','APS_SIM','simulated',true,
           'processCode',proc.c_process_code,'processName',proc.c_process_name,
           'mode','数量型'));
      insert into t_mst_tooling_process_binding
        (c_binding_id,c_tool_id,c_process_id,c_process_code,c_process_name,
         c_status,c_binding_status,c_source,c_created_by)
      values
        ('SIM-BIND-' || proc.c_process_code || '-' || lpad(slot::text,2,'0'),
         tool_id,proc.c_process_id,proc.c_process_code,proc.c_process_name,
         'active','active','APS_SIM','SYSTEM');
    end loop;
  end loop;
end $$;
