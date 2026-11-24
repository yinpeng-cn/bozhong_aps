-- 设备与工艺绑定的设备级节拍参数。
-- 设备工艺参数属于能力绑定本身，不能放在产品工艺的批量节拍里。
alter table t_res_process_binding
    add column if not exists n_standard_takt numeric(18,6),
    add column if not exists c_takt_unit varchar(32) not null default 'piece/hour',
    add column if not exists n_setup_minutes numeric(18,6) not null default 0,
    add column if not exists j_binding_data jsonb not null default '{}'::jsonb;

update t_res_process_binding
set c_takt_unit = case when n_standard_takt is null then 'piece/hour' else coalesce(nullif(c_takt_unit, ''), 'minute') end,
    n_setup_minutes = greatest(coalesce(n_setup_minutes, 0), 0),
    j_binding_data = coalesce(j_binding_data, '{}'::jsonb)
where n_standard_takt is null or c_takt_unit is null or c_takt_unit = '' or n_setup_minutes is null or j_binding_data is null;

alter table t_res_process_binding alter column c_takt_unit set default 'piece/hour';

comment on column t_res_process_binding.n_standard_takt is '设备绑定工艺的标准节拍，按 c_takt_unit 解释';
comment on column t_res_process_binding.c_takt_unit is '设备工艺节拍单位：minute/hour/piece/hour';
comment on column t_res_process_binding.n_setup_minutes is '设备绑定工艺的工序准备时间，分钟';
comment on column t_res_process_binding.j_binding_data is '设备工艺绑定扩展参数';
