-- 工艺页面维护的标准工时属于 APS 本地配置，不能被后续 K3 实时同步覆盖。
ALTER TABLE t_mst_route_process
    ADD COLUMN IF NOT EXISTS b_manual_override boolean NOT NULL DEFAULT false;

-- 将已经保存到路线 JSON 的人工节拍恢复到排程实际读取的工序主档。
-- 旧版本把它们写进了 JSON，但 K3 同步随后把主档清成 0，导致页面看似
-- 已配置而排程引擎读到缺失工时。仅恢复明确标记为 APS 人工维护的记录。
UPDATE t_mst_route_process p
SET n_standard_duration = CASE
        WHEN NULLIF(item->>'standardDuration', '') IS NOT NULL
             AND (item->>'standardDuration')::numeric > 0
          THEN (item->>'standardDuration')::numeric
        ELSE p.n_standard_duration
    END,
    c_duration_unit = 'minute',
    j_process_constraints = (p.j_process_constraints || COALESCE(item->'constraints', '{}'::jsonb))
        || jsonb_build_object('durationQuality', 'CONFIGURED'),
    b_manual_override = true,
    d_update_time = now()
FROM t_mst_route_process_route r
CROSS JOIN LATERAL jsonb_array_elements(COALESCE(r.j_route_data->'processes', '[]'::jsonb)) item
WHERE p.c_route_id = r.c_route_id
  AND COALESCE(item->>'processCode', '') = p.c_process_code
  AND COALESCE(item->'constraints'->>'durationSource', '') IN ('APS_TAKT_RATE', 'APS_IMPLEMENTATION')
  AND NULLIF(item->>'standardDuration', '') IS NOT NULL
  AND (item->>'standardDuration')::numeric > 0;

-- 修复早期版本解析“10,000 件/小时”时只取到逗号前的“10”，导致
-- 排程把 5,000 件误算成 30,000 分钟。以已保存的人工节拍文本为准重算。
UPDATE t_mst_route_process p
SET n_standard_duration = 60.0 / rate.rate_per_hour,
    j_process_constraints = (p.j_process_constraints || jsonb_build_object(
        'ratePerHour', rate.rate_per_hour,
        'durationSource', 'APS_TAKT_RATE',
        'durationQuality', 'CONFIGURED')),
    b_manual_override = true,
    d_update_time = now()
FROM t_mst_route_process_route r
CROSS JOIN LATERAL jsonb_array_elements(COALESCE(r.j_route_data->'variants', '[]'::jsonb)) v
CROSS JOIN LATERAL jsonb_each(COALESCE(v->'config'->'takt', '{}'::jsonb)) takt(process_name, config)
CROSS JOIN LATERAL (
    SELECT regexp_replace(COALESCE(takt.config->>'rate', ''), '[^0-9.]', '', 'g')::numeric AS rate_per_hour
) rate
WHERE p.c_route_id = r.c_route_id
  AND p.c_process_name = takt.process_name
  AND rate.rate_per_hour > 0
  AND COALESCE(takt.config->>'rate', '') ~ '[0-9]'
  AND COALESCE(takt.config->>'rate', '') LIKE '%小时%';

-- 早期人工保存没有路线 JSON 标记时，主档本身仍然是人工维护值。
UPDATE t_mst_route_process
SET b_manual_override = true
WHERE d_source_update_time IS NULL
  AND COALESCE(n_standard_duration, 0) > 0;

-- 候选版本由旧逻辑生成且没有输入快照，无法证明其任务来自当前排程
-- 输入，不能继续被加载或采纳。保留版本和任务用于审计，但隔离为历史版本。
UPDATE t_aps_version_schedule_version v
SET c_schedule_status = 'archived', d_update_time = now()
FROM t_aps_run_algorithm_run r
WHERE r.c_algorithm_run_id = v.c_algorithm_run_id
  AND v.c_schedule_status = 'candidate'
  AND v.c_schedule_version_type = 'candidate'
  AND COALESCE(r.j_input_summary->'orders', '[]'::jsonb) = '[]'::jsonb;
