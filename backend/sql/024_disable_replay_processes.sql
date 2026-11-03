-- 自动化回放测试产生的工序只用于测试，不得进入客户可选的本地工序主数据。
-- 保留记录用于审计，停用后不会出现在 /aps/processes 或设备绑定选择器中。
update t_mst_local_process
set c_status='disabled', d_update_time=now()
where c_status <> 'disabled'
  and (c_process_code like 'PROC-REPLAY-%'
       or c_process_name='回放工序');

update t_res_process_binding
set c_status='disabled', d_update_time=now()
where c_process_id in (
    select c_process_id from t_mst_local_process
    where c_process_code like 'PROC-REPLAY-%'
       or c_process_name='回放工序'
);
