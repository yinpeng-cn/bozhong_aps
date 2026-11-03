insert into t_sys_base_user (c_user_id,c_username,c_display_name,c_password_hash,c_user_status,b_enabled)
select 'user-admin','admin','管理员','pbkdf2$sha256$240000$Ym96aG9uZy1kZXYtc2FsdA==$WQuXmjDLyTtHlrLK0dKi2ysA8k4FAMxZxr-NDFe1sB8=','active',true
where not exists (select 1 from t_sys_base_user where c_username='admin');
insert into t_sys_base_role (c_role_id,c_role_code,c_role_name,j_data_scope)
select 'role-planner','planner','生产计划员','{"workshops":"*"}'::jsonb
where not exists (select 1 from t_sys_base_role where c_role_code='planner');
insert into t_cfg_rule_schedule_rule_version (c_rule_version_id,c_rule_version_no,c_rule_status,j_rule_snapshot,c_created_by,d_published_time)
select 'rule-default','V1.0','published','{"gradeOrder":["S","A","B","C"],"dueToleranceDays":3,"freezeStatuses":["completed","running","dispatched","locked"]}'::jsonb,'user-admin',now()
where not exists (select 1 from t_cfg_rule_schedule_rule_version where c_rule_version_id='rule-default');
