# 数据库脚本

数据库：`bozhong_schema`（本地 PostgreSQL）。

按顺序执行：

```bash
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/001_bozhong_core.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/002_bozhong_business.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/003_seed_dev.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/004_acl_and_integration_config.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/005_pool_attributes.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/006_material_mock.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/007_material_arrival.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/008_route_mock.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/009_joint_plans.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/010_concurrency.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/011_auth_revocation.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/012_schedule_integrity.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/013_source_time_integrity.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/014_mes_compensation.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/015_workshop_timezone.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/016_production_execution_baseline.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/017_protocol_integrity.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/018_bom_history.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/019_resource_areas.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/020_device_debug_time.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/031_sync_route_process_catalog.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/032_seed_sim_tooling_by_process.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/033_seed_sim_equipment_by_process.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/034_schedule_working_clock.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/035_customer_grade_defaults.sql
psql -d bozhong_schema -v ON_ERROR_STOP=1 -f sql/036_order_erp_plan_times.sql
```

脚本按版本递增。所有业务关系由应用层校验，脚本不声明 `PRIMARY KEY` 或 `FOREIGN KEY`，符合博众数据库设计规范；业务标识使用唯一约束/索引，`n_record_seq` 仅作为记录序列。生产环境不得使用 `003_seed_dev.sql` 中的开发账号和演示数据。

`034_schedule_working_clock.sql` 保存排程求解的有效生产分钟、准备时间及跨日工作段，避免将夜间停机误算为生产工时。

`035_customer_grade_defaults.sql` 将新客户和新订单等级默认值设为 C，只回填客户主档中的 NULL/空白等级及缺失生效时间，保留已有人工 S/A/B/C；历史订单快照不回填。已有环境仅增量执行本脚本，不重跑初始化或演示数据脚本。

`036_order_erp_plan_times.sql` 独立保存 ERP 计划开工、计划完工及原单类型；不自动修改已有时间。已有订单的业务时间只能从对应金蝶明细核对后更新，不允许使用导入时间回填。
