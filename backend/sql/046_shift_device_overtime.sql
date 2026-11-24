-- 设备级加班时段：班次模板的标准班次之外，按车间和设备追加可排产时间。
alter table if exists t_res_shift_template
    add column if not exists j_device_overtime jsonb not null default '[]'::jsonb;

comment on column t_res_shift_template.j_device_overtime is
    '设备级加班时段，数组元素为 {workshop,resourceIds,start,end}；仅匹配设备追加产能';
