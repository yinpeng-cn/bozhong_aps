-- 权限管理增量模型（无权限有效期；沿用项目手工 SQL 迁移方式）
-- 规则：默认拒绝；授权记录仅表达允许，数据范围由独立绑定表控制；不声明外键。

create table if not exists t_sys_acl_permission_catalog (
    n_record_seq bigint generated always as identity,
    c_permission_code varchar(128) not null,
    c_permission_name varchar(128) not null,
    c_module varchar(64) not null,
    c_resource varchar(128) not null,
    c_default_action varchar(32) not null default 'read',
    c_risk_level varchar(16) not null default 'normal',
    c_matrix_group varchar(64),
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_permission_code)
);

alter table t_sys_acl_role_permission
    add column if not exists c_scope_type varchar(32) not null default 'all';
alter table t_sys_acl_role_permission
    add column if not exists j_scope_config jsonb not null default '{}'::jsonb;

-- 补偿任务也必须携带接口维度，供接口运维按绑定范围查询和操作。
alter table t_int_mes_compensation_task
    add column if not exists c_interface_no varchar(64) not null default 'IF-MES-003';
create index if not exists idx_mes_compensation_interface
    on t_int_mes_compensation_task(c_interface_no,c_status,d_create_time);

create table if not exists t_sys_acl_scope_binding (
    n_record_seq bigint generated always as identity,
    c_binding_id varchar(64) not null,
    c_principal_type varchar(16) not null,
    c_principal_id varchar(64) not null,
    c_scope_type varchar(32) not null,
    c_scope_value varchar(128) not null,
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_binding_id),
    unique (c_principal_type,c_principal_id,c_scope_type,c_scope_value),
    check (c_principal_type in ('user','role')),
    check (c_scope_type in ('all','business','self','customer','workshop','interface'))
);
create index if not exists idx_acl_scope_principal on t_sys_acl_scope_binding(c_principal_type,c_principal_id,c_scope_type,b_enabled);

alter table t_sys_acl_user_role
    add column if not exists b_enabled boolean not null default true;

alter table t_aps_eval_promise_evaluation
    add column if not exists c_created_by varchar(64);
create index if not exists idx_t_aps_eval_created_by on t_aps_eval_promise_evaluation(c_created_by,d_create_time);

create table if not exists t_ord_order_business_owner (
    n_record_seq bigint generated always as identity,
    c_order_id varchar(64) not null,
    c_user_id varchar(64) not null,
    c_owner_type varchar(32) not null default 'business',
    b_enabled boolean not null default true,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_order_id,c_user_id,c_owner_type)
);
create index if not exists idx_ord_business_owner_user on t_ord_order_business_owner(c_user_id,b_enabled,c_order_id);

create table if not exists t_aps_task_adjustment_request (
    n_record_seq bigint generated always as identity,
    c_request_id varchar(64) not null,
    c_task_id varchar(64) not null,
    c_order_id varchar(64),
    c_request_status varchar(32) not null default 'pending',
    c_requested_by varchar(64) not null,
    c_approved_by varchar(64),
    d_requested_time timestamptz not null default now(),
    d_decided_time timestamptz,
    d_applied_time timestamptz,
    d_old_start_time timestamptz,
    d_old_end_time timestamptz,
    d_requested_start_time timestamptz not null,
    d_requested_end_time timestamptz not null,
    c_reason varchar(1000) not null,
    c_decision_remark varchar(1000),
    j_before_data jsonb not null default '{}'::jsonb,
    j_after_data jsonb not null default '{}'::jsonb,
    d_create_time timestamptz not null default now(),
    d_update_time timestamptz,
    unique (c_request_id)
);
create index if not exists idx_task_adjust_request_status on t_aps_task_adjustment_request(c_request_status,d_requested_time);
create index if not exists idx_task_adjust_request_user on t_aps_task_adjustment_request(c_requested_by,d_requested_time);

-- 权限目录：页面矩阵按 module/resource 聚合，接口仍可按细粒度 code 校验。
insert into t_sys_acl_permission_catalog(c_permission_code,c_permission_name,c_module,c_resource,c_default_action,c_risk_level,c_matrix_group)
values
 ('ORDER_POOL','生产计划池','planning','order_pool','read','normal','计划采纳/下发'),
 ('ORDER_POOL_VIEW','生产计划池查看','planning','order_pool','read','normal','计划采纳/下发'),
 ('SCHEDULE_PARAM_VIEW','排产参数查看','schedule','schedule_param','read','normal','排产参数'),
 ('SCHEDULE_PARAM_MANAGE','排产参数管理','schedule','schedule_param','write','high','排产参数'),
 ('EVALUATION_VIEW','评估记录查看','evaluation','evaluation','read','normal','评估参数'),
 ('EVALUATION_USE','可承诺评估','evaluation','evaluation','write','normal','评估参数'),
 ('EVALUATION_PARAM_MANAGE','评估参数管理','evaluation','evaluation_param','write','high','评估参数'),
 ('SCHEDULE_RUN','执行排程','planning','schedule_run','write','high','计划采纳/下发'),
 ('SCHEDULE_VERSION_VIEW','排程版本查看','planning','schedule_version','read','normal','计划采纳/下发'),
 ('SCHEDULE_ADOPT','采纳计划','planning','schedule_adopt','write','high','计划采纳/下发'),
 ('RULE_PUBLISH','排产规则发布','schedule','rule_publish','write','high','排产参数'),
 ('MES_PUSH','下发计划','integration','mes_push','write','high','计划采纳/下发'),
 ('TASK_ADJUST','任务调整（兼容）','execution','task_adjust','write','high','人工调整/锁定'),
 ('TASK_ADJUST_REQUEST','申请人工调整','execution','task_adjust_request','write','high','人工调整/锁定'),
 ('TASK_ADJUST_APPROVE','审批人工调整','execution','task_adjust_approve','write','high','人工调整/锁定'),
 ('ORDER_LOCK','订单锁定/解锁','execution','order_lock','write','high','人工调整/锁定'),
 ('MES_COMPENSATION_VIEW','接口补偿查看','integration','mes_compensation','read','normal','接口补偿'),
 ('MES_COMPENSATION_RETRY','接口补偿重试','integration','mes_compensation','write','high','接口补偿'),
 ('AUDIT','审计查看','audit','operation_log','read','normal','审计查看'),
 ('MASTER_DATA_WRITE','基础数据维护（兼容）','master','master_data','write','high','基础数据'),
 ('PERMISSION_MANAGE','权限管理','iam','permission','write','critical','权限管理'),
 ('ROLE_MANAGE','角色管理','iam','role','write','critical','权限管理'),
 ('USER_MANAGE','用户管理','iam','user','write','critical','权限管理'),
 ('INTERFACE_LOG_VIEW','接口日志查看','integration','interface_log','read','normal','接口补偿'),
 ('OUTSOURCE_MANAGE','委外任务管理','execution','outsource','write','high','人工调整/锁定'),
 ('RISK_CLOSE','风险处理','execution','risk','write','high','风险处理')
on conflict (c_permission_code) do update set
 c_permission_name=excluded.c_permission_name,c_module=excluded.c_module,c_resource=excluded.c_resource,
 c_default_action=excluded.c_default_action,c_risk_level=excluded.c_risk_level,c_matrix_group=excluded.c_matrix_group,
 b_enabled=true,d_update_time=now();

-- 图片中的五个业务角色；保留 planner 代码兼容已有账号和接口。
insert into t_sys_base_role(c_role_id,c_role_code,c_role_name,j_data_scope,b_enabled)
values
 ('role-system-admin','system_admin','系统管理员','{"scope":"all"}'::jsonb,true),
 ('role-planner','planner','计划管理员','{"scope":"business"}'::jsonb,true),
 ('role-sales','sales','业务/销售','{"scope":"self"}'::jsonb,true),
 ('role-production','production','生产管理','{"scope":"business"}'::jsonb,true),
 ('role-interface-ops','interface_ops','接口运维','{"scope":"interface"}'::jsonb,true)
on conflict (c_role_code) do update set c_role_name=excluded.c_role_name,j_data_scope=excluded.j_data_scope,b_enabled=true;

insert into t_sys_acl_user_role(c_user_id,c_role_id,b_enabled)
values ('user-admin','role-system-admin',true),('user-admin','role-planner',true)
on conflict (c_user_id,c_role_id) do update set b_enabled=true;

-- 系统管理员拥有目录中的全部授权；其他角色按图示矩阵初始化。
insert into t_sys_acl_role_permission(c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config)
select 'role-system-admin',c_permission_code,c_default_action,'all','{}'::jsonb
from t_sys_acl_permission_catalog where b_enabled=true
on conflict (c_role_id,c_permission_code,c_permission_action) do update set c_scope_type='all',j_scope_config='{}'::jsonb;

insert into t_sys_acl_role_permission(c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config)
values
 ('role-planner','ORDER_POOL','read','business','{}'),('role-planner','ORDER_POOL_VIEW','read','business','{}'),
 ('role-planner','SCHEDULE_PARAM_VIEW','read','business','{}'),('role-planner','EVALUATION_VIEW','read','business','{}'),
 ('role-planner','SCHEDULE_RUN','write','business','{}'),('role-planner','SCHEDULE_ADOPT','write','business','{}'),
 ('role-planner','MES_PUSH','write','business','{}'),('role-planner','TASK_ADJUST','write','business','{}'),('role-planner','TASK_ADJUST_APPROVE','write','business','{}'),
 ('role-planner','ORDER_LOCK','write','business','{}'),('role-planner','AUDIT','read','business','{}'),
 ('role-planner','RULE_PUBLISH','write','business','{}'),('role-planner','MASTER_DATA_WRITE','write','business','{}'),('role-planner','OUTSOURCE_MANAGE','write','business','{}'),('role-planner','RISK_CLOSE','write','business','{}'),
 ('role-sales','ORDER_POOL','read','self','{}'),('role-sales','ORDER_POOL_VIEW','read','self','{}'),
 ('role-sales','EVALUATION_VIEW','read','self','{}'),('role-sales','EVALUATION_USE','write','self','{}'),
 ('role-sales','AUDIT','read','self','{}'),
 ('role-production','ORDER_POOL','read','business','{}'),('role-production','ORDER_POOL_VIEW','read','business','{}'),
 ('role-production','SCHEDULE_PARAM_VIEW','read','business','{}'),('role-production','EVALUATION_VIEW','read','business','{}'),
 ('role-production','SCHEDULE_VERSION_VIEW','read','business','{}'),('role-production','TASK_ADJUST_REQUEST','write','business','{}'),
 ('role-production','AUDIT','read','business','{}'),
 ('role-interface-ops','MES_COMPENSATION_VIEW','read','interface','{}'),('role-interface-ops','MES_COMPENSATION_RETRY','write','interface','{}'),
 ('role-interface-ops','INTERFACE_LOG_VIEW','read','interface','{}'),('role-interface-ops','AUDIT','read','interface','{}')
on conflict (c_role_id,c_permission_code,c_permission_action) do update set c_scope_type=excluded.c_scope_type,j_scope_config=excluded.j_scope_config;

insert into t_sys_acl_scope_binding(c_binding_id,c_principal_type,c_principal_id,c_scope_type,c_scope_value)
values
 ('scope-role-system-all','role','role-system-admin','all','*'),
 ('scope-role-planner-business','role','role-planner','business','*'),
 ('scope-role-sales-self','role','role-sales','self','*'),
 ('scope-role-production-business','role','role-production','business','*'),
 ('scope-role-interface','role','role-interface-ops','interface','*')
on conflict (c_principal_type,c_principal_id,c_scope_type,c_scope_value) do update set b_enabled=true;

-- 历史评估记录没有创建人时归属系统账号，避免新数据范围查询丢失旧记录。
update t_aps_eval_promise_evaluation set c_created_by='user-admin' where c_created_by is null;

-- 权限目录和角色变更统一使用现有审计表，不新增第二套日志体系。
create index if not exists idx_acl_role_permission_code on t_sys_acl_role_permission(c_permission_code,c_permission_action);
