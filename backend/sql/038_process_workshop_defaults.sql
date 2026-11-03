-- 用户指定设备所属车间；工序车间仅为新增资源默认建议。
-- 不更新任何设备、工装、日历或排程任务。
alter table t_mst_process_workshop drop constraint if exists ck_process_workshop_active;
alter table t_mst_process_workshop drop constraint if exists t_mst_process_workshop_check;
alter table t_mst_process_workshop add constraint ck_process_workshop_active check (
 c_status <> 'active' or (c_workshop_code is not null and length(trim(c_workshop_code)) > 0
 and c_workshop_code not in ('待配置','全厂','全厂共享','—'))
);
comment on column t_mst_process_workshop.c_workshop_code is '新增资源的默认建议车间；不限制设备工序能力或排程候选';
