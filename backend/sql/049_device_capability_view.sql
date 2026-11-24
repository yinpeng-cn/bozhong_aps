begin;

-- Match Intl.Collator('zh-CN', {numeric:true, sensitivity:'base'}) on the equipment page.
create collation if not exists aps_device_display_order
    (provider = icu, locale = 'zh-CN-u-kn-true-ks-level1', deterministic = false);

with added_permission as (
insert into t_sys_acl_permission_catalog
    (c_permission_code,c_permission_name,c_module,c_resource,c_default_action,c_risk_level,c_matrix_group)
values ('DEVICE_CAPABILITY_VIEW','设备与能力查询','master','device_capability','read','normal','基础数据')
on conflict (c_permission_code) do nothing returning c_permission_code
)

-- Existing rolling-plan readers can use the new feed with the same workshop scope.
insert into t_sys_acl_role_permission
    (c_role_id,c_permission_code,c_permission_action,c_scope_type,j_scope_config)
select distinct on (c_role_id) c_role_id,'DEVICE_CAPABILITY_VIEW','read',c_scope_type,j_scope_config
from t_sys_acl_role_permission
where exists (select 1 from added_permission)
  and c_permission_code='SCHEDULE_VERSION_VIEW' and c_permission_action in ('read','write')
order by c_role_id, (c_permission_action='read') desc
on conflict (c_role_id,c_permission_code,c_permission_action) do nothing;

commit;
