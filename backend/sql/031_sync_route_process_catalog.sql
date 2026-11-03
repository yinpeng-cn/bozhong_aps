-- 设备能力的工序目录必须与 Node-RED/K3 路线快照一致。
-- local_process 仅作为设备绑定外键，不代表另一套由 APS 维护的工序主档。
insert into t_mst_local_process
    (c_process_id,c_process_code,c_process_name,c_process_type,c_status,c_created_by)
select
    'K3-PROC-' || md5(c_process_code),
    c_process_code,
    max(c_process_name),
    'route',
    'active',
    'SYSTEM'
from t_mst_route_process
where nullif(trim(c_process_code),'') is not null
group by c_process_code
on conflict(c_process_code) do update set
    c_process_name=excluded.c_process_name,
    c_process_type='route',
    c_status='active',
    d_update_time=now();

-- 路线已同步的工序名称是唯一展示来源。
update t_mst_local_process lp
set c_process_name=src.c_process_name,
    c_process_type='route',
    c_status='active',
    d_update_time=now()
from (
    select c_process_code,max(c_process_name) as c_process_name
    from t_mst_route_process
    where nullif(trim(c_process_code),'') is not null
    group by c_process_code
) src
where lp.c_process_code=src.c_process_code;

-- 旧的本地演示/手工工序不属于真实路线目录，停用但保留外键历史。
update t_mst_local_process lp
set c_status='disabled', d_update_time=now()
where lp.c_status='active'
  and not exists (
      select 1 from t_mst_route_process rp
      where rp.c_process_code=lp.c_process_code
  );
