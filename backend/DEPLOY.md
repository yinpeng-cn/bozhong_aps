# 博众 APS 本地部署说明

## PostgreSQL

```bash
createdb bozhong_schema
psql -d bozhong_schema -f sql/001_bozhong_core.sql
psql -d bozhong_schema -f sql/002_bozhong_business.sql
# 仅开发环境执行
psql -d bozhong_schema -f sql/003_seed_dev.sql
# 开发和生产都执行权限/接口配置表脚本；生产账号和权限由运维替换
psql -d bozhong_schema -f sql/004_acl_and_integration_config.sql
psql -d bozhong_schema -f sql/005_pool_attributes.sql
psql -d bozhong_schema -f sql/006_material_mock.sql
psql -d bozhong_schema -f sql/007_material_arrival.sql
psql -d bozhong_schema -f sql/008_route_mock.sql
psql -d bozhong_schema -f sql/009_joint_plans.sql
psql -d bozhong_schema -f sql/010_concurrency.sql
psql -d bozhong_schema -f sql/011_auth_revocation.sql
psql -d bozhong_schema -f sql/012_schedule_integrity.sql
psql -d bozhong_schema -f sql/013_source_time_integrity.sql
psql -d bozhong_schema -f sql/014_mes_compensation.sql
psql -d bozhong_schema -f sql/015_workshop_timezone.sql
psql -d bozhong_schema -f sql/016_production_execution_baseline.sql
psql -d bozhong_schema -f sql/017_protocol_integrity.sql
psql -d bozhong_schema -f sql/018_bom_history.sql
psql -d bozhong_schema -f sql/019_resource_areas.sql
psql -d bozhong_schema -f sql/020_device_debug_time.sql
psql -d bozhong_schema -f sql/021_order_product_route_fields.sql
psql -d bozhong_schema -f sql/022_tooling_process_binding.sql
psql -d bozhong_schema -f sql/024_disable_replay_processes.sql
psql -d bozhong_schema -f sql/025_disable_demo_processes.sql
# 已有开发库清理演示/测试业务数据（执行前请确认已备份）
psql -d bozhong_schema -f sql/026_cleanup_demo_data.sql
psql -d bozhong_schema -f sql/027_cleanup_remaining_test_fixtures.sql
```

## 服务

```bash
cd backend
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp env/.env.example env/.env.dev
./run_dev.sh
```

本机健康检查：`GET http://127.0.0.1:8001/api/v1/health`。局域网访问时使用部署主机的局域网 IP，例如 `http://192.168.16.120:8001/api/v1/health`。OpenAPI：`http://<aps-host>:8001/docs`。

生产环境必须设置独立 `DATABASE_URL`、`SECRET_KEY`，替换开发账号认证实现，关闭调试模式，并使用 HTTPS、外部身份认证和正式 ERP/MES 连接配置。

MES 超时补偿联试还需配置 `MES_STATUS_URL`（若为空则按 `MES_BASE_URL` 自动拼接状态查询路径）和现场安全注入的 `MES_API_TOKEN`；生产配置会拒绝模板地址、非 HTTPS 地址和通配跨域。

生产配置模板见 `env/.env.production.example`。其中 ERP/MES 地址、认证方式、字段映射和网络白名单必须由甲方/运维提供后填写；模板中的尖括号占位符不能直接部署。
psql -d bozhong_schema -f sql/009_joint_plans.sql
psql -d bozhong_schema -f sql/010_concurrency.sql
psql -d bozhong_schema -f sql/011_auth_revocation.sql


## 2026-11-02 车间绑定升级

已有环境先应用 `sql/037_process_workshop_binding.sql`，再启动本轮后端。主排程、滚动排程、承诺评估和人工选设备共用工序车间校验。

当前开发库已完成本轮迁移及模拟资源归属整理。其他模拟环境可在项目根目录先运行
`PYTHONPATH=backend python3 backend/tools/apply_sim_workshop_binding.py` 预演，核对统计后加 `--apply` 应用。
脚本只整理明确带 `sourceSystem=APS_SIM`、`simulated=true` 的资源，保留原 ID，补足实例并为四车间创建 120 天模拟日历；不重排已有任务。
默认起日为本轮实施日，可用 `--start YYYY-MM-DD` 设置模拟区间。正式现场班次须按实际维护，不应用该脚本代替现场资源建档。
不要重跑旧的 032/033 删除重建种子来升级已有环境；这些历史脚本会重建模拟资源并写入旧车间。


### 车间默认值修正

前轮 037 的固定工序车间策略已按用户要求取消。已有环境在启动本轮代码前应用 `sql/038_process_workshop_defaults.sql`。设备车间与工序能力分别维护，默认车间仅用于新增设备建议。038 不重分配设备、不修改日历、不重新排程。
当前本地库已应用 038。模拟资源脚本已改为保留已有设备车间，仅为未设置车间的模拟资源提供默认值，不要用旧版脚本覆盖客户设置。
