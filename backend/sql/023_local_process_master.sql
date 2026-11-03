-- 企业本地工序主数据与设备适配关系；路线工序只作为来源快照，不直接充当设备能力清单。
create table if not exists t_mst_local_process (
    c_process_id varchar(64) primary key,
    c_process_code varchar(128) not null unique,
    c_process_name varchar(255) not null,
    c_process_type varchar(64),
    c_status varchar(32) not null default 'active',
    c_description varchar(500),
    c_created_by varchar(64),
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz
);
create table if not exists t_res_process_binding (
    c_binding_id varchar(64) primary key,
    c_resource_id varchar(64) not null references t_res_base_resource(c_resource_id),
    c_process_id varchar(64) not null references t_mst_local_process(c_process_id),
    n_priority integer not null default 0,
    c_status varchar(32) not null default 'active',
    c_created_by varchar(64),
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique(c_resource_id,c_process_id)
);
insert into t_mst_local_process(c_process_id,c_process_code,c_process_name,c_process_type,c_created_by)
select min(c_process_id),c_process_code,max(c_process_name),max(c_process_type),'SYSTEM'
from t_mst_route_process group by c_process_code
on conflict(c_process_code) do nothing;
