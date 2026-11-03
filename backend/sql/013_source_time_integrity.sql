-- 增量接口统一使用源系统更新时间做乱序保护。
ALTER TABLE t_mst_route_process_route ADD COLUMN IF NOT EXISTS d_source_update_time timestamptz;
ALTER TABLE t_mst_route_process ADD COLUMN IF NOT EXISTS d_source_update_time timestamptz;
ALTER TABLE t_res_calendar_work_calendar ADD COLUMN IF NOT EXISTS d_source_update_time timestamptz;
