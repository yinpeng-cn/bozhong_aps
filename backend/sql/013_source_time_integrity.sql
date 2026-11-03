-- 增量接口统一使用源系统更新时间做乱序保护。
ALTER TABLE t_mst_route_process_route ADD COLUMN IF NOT EXISTS d_source_update_time timestamptz;
ALTER TABLE t_mst_route_process ADD COLUMN IF NOT EXISTS d_source_update_time timestamptz;
ALTER TABLE t_res_calendar_work_calendar ADD COLUMN IF NOT EXISTS d_source_update_time timestamptz;

-- 本地模拟库只补齐当前日期的明确生产日历，后续日期仍必须由 ERP/日历接口同步。
INSERT INTO t_res_calendar_work_calendar
    (c_calendar_id,c_workshop_code,d_calendar_date,j_work_periods,b_working_day)
SELECT 'BOOTSTRAP-'||c_workshop_code||'-'||current_date::text,c_workshop_code,current_date,
       '[{"start":"08:00","end":"18:00"}]'::jsonb,true
FROM t_res_base_resource
WHERE c_workshop_code IS NOT NULL
ON CONFLICT (c_workshop_code,d_calendar_date) DO NOTHING;
