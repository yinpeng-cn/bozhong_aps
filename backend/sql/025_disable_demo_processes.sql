-- 开发种子、模拟联调和接口回放使用的本地工序不属于客户生产主数据。
-- 只停用，不删除历史引用，避免破坏已有测试/审计记录。
update t_mst_local_process
set c_status='disabled', d_update_time=now()
where c_process_code in (
    'P1','P2','PRINT','FORMING','LAMINATION',
    'SIM-OP-001','SIM-OP-PACK','SIM-OP-PRINT'
)
   or c_process_name in ('工序A','工序B','工序1','工序2','印刷','成型','覆膜','SIM工序','模拟包装','模拟印刷');

update t_res_process_binding
set c_status='disabled', d_update_time=now()
where c_process_id in (
    select c_process_id from t_mst_local_process
    where c_status='disabled'
      and (
        c_process_code in ('P1','P2','PRINT','FORMING','LAMINATION','SIM-OP-001','SIM-OP-PACK','SIM-OP-PRINT')
        or c_process_name in ('工序A','工序B','工序1','工序2','印刷','成型','覆膜','SIM工序','模拟包装','模拟印刷')
      )
);
