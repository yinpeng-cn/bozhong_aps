-- 权限关系与正式外部系统配置登记
create table if not exists t_sys_acl_user_role (
    n_record_seq bigint generated always as identity,
    c_user_id varchar(64) not null,
    c_role_id varchar(64) not null,
    d_create_time timestamptz not null default now(),
    unique (c_user_id,c_role_id)
);
create table if not exists t_sys_acl_role_permission (
    n_record_seq bigint generated always as identity,
    c_role_id varchar(64) not null,
    c_permission_code varchar(128) not null,
    c_permission_action varchar(32) not null,
    d_create_time timestamptz not null default now(),
    unique (c_role_id,c_permission_code,c_permission_action)
);
insert into t_sys_acl_user_role(c_user_id,c_role_id)
select 'user-admin','role-planner' where not exists (select 1 from t_sys_acl_user_role where c_user_id='user-admin' and c_role_id='role-planner');
insert into t_sys_acl_role_permission(c_role_id,c_permission_code,c_permission_action)
select 'role-planner',v.code,v.action from (values
 ('ORDER_POOL','read'),('ORDER_LOCK','write'),('SCHEDULE_RUN','write'),('SCHEDULE_ADOPT','write'),('TASK_ADJUST','write'),('MES_PUSH','write'),('RISK_CLOSE','write'),('AUDIT','read')
) v(code,action) where not exists (select 1 from t_sys_acl_role_permission where c_role_id='role-planner' and c_permission_code=v.code and c_permission_action=v.action);
insert into t_sys_acl_role_permission(c_role_id,c_permission_code,c_permission_action)
select 'role-planner',v.code,v.action from (values ('RULE_PUBLISH','write')) v(code,action)
where not exists (select 1 from t_sys_acl_role_permission where c_role_id='role-planner' and c_permission_code=v.code and c_permission_action=v.action);
insert into t_sys_acl_role_permission(c_role_id,c_permission_code,c_permission_action)
select 'role-planner','MASTER_DATA_WRITE','write'
where not exists (select 1 from t_sys_acl_role_permission where c_role_id='role-planner' and c_permission_code='MASTER_DATA_WRITE' and c_permission_action='write');
