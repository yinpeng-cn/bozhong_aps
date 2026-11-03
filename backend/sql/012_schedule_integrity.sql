begin;
-- 排产版本完整性：同一时刻只能存在一个正式版本。
-- 冲突时明确失败并回滚，先执行以下清单确认需要归档的历史版本：
-- select c_schedule_version_id,c_schedule_version_no,d_adopted_time
-- from t_aps_version_schedule_version where c_schedule_status='formal'
-- order by d_adopted_time desc nulls last;
do $$
begin
  if (select count(*) from t_aps_version_schedule_version where c_schedule_status='formal') > 1 then
    raise exception 'SCHEDULE_FORMAL_CONFLICT: formal versions must be archived before migration';
  end if;
end $$;
create unique index if not exists uq_aps_one_formal_schedule_version
    on t_aps_version_schedule_version (c_schedule_status)
    where c_schedule_status = 'formal';

commit;

-- 回滚（单独执行）：drop index if exists uq_aps_one_formal_schedule_version;
