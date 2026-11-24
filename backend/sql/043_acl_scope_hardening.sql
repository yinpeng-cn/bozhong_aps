-- ACL 范围加固（幂等，须在 042_acl_permission_management.sql 之后执行）
-- 无权限有效期；本迁移只补齐接口维度和角色矩阵修正。

-- 补偿记录原先没有接口归属，历史行归入 MES 下发接口。
alter table t_int_mes_compensation_task
    add column if not exists c_interface_no varchar(64) not null default 'IF-MES-003';
update t_int_mes_compensation_task
   set c_interface_no='IF-MES-003'
 where c_interface_no is null or btrim(c_interface_no)='';
create index if not exists idx_mes_compensation_interface
    on t_int_mes_compensation_task(c_interface_no,c_status,d_create_time);

-- 计划管理员负责人工调整审批和风险关闭；接口运维只处理接口日志/补偿，
-- 不能绕过正式排程流程直接下发 MES。
insert into t_sys_acl_role_permission
    (c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config)
values
    ('role-planner','TASK_ADJUST_APPROVE','write','business','{}'::jsonb),
    ('role-planner','RISK_CLOSE','write','business','{}'::jsonb)
on conflict (c_role_id,c_permission_code,c_permission_action) do update
    set c_scope_type=excluded.c_scope_type,j_scope_config=excluded.j_scope_config;

delete from t_sys_acl_role_permission
 where c_role_id='role-interface-ops'
   and c_permission_code='MES_PUSH';
