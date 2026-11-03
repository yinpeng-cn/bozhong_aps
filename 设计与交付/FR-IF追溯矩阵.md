# 博众 APS FR/IF 追溯矩阵

本矩阵对应《博众APS排程系统特性设计.docx》和《博众APS排程系统开发规范.md》。接口以运行服务的 `/docs` 为最终契约。

| 编号 | 后端能力/接口 | 数据对象 | 验证证据 |
|---|---|---|---|
| FR-01 | `/api/v1/auth/login`、`/auth/logout` | 用户、角色 | `test_password_is_hashed_and_wrong_password_rejected` |
| FR-02 | `/prototype/` 原型导航 | 页面原型 | 原型 HTTP 200、JS 语法检查 |
| FR-03 | `/aps/products`、`/aps/routes`、ERP 产品/路线同步 | 产品、路线、工序 | ERP 同步接口测试；`test_route_duration_units.py`；`test_k3_route_mapping.py`；标准工时统一落库为分钟/工单 |
| FR-04 | `/aps/resources`、ERP 资源/日历同步 | 设备、日历 | ERP 资源/日历同步接口测试；登录后工艺页重新加载 `/aps/resources`；`processCodes` 反向生成候选设备 |
| FR-05 | `/aps/customers`、客户同步 | 客户等级 | 客户同步接口测试 |
| FR-06 | `/aps/rules`、规则发布/对比 | 规则版本 | 规则接口与版本表 |
| FR-07 | `/aps/evaluations/{orderId}/run` | 评估快照 | 评估接口测试 |
| FR-08 | `POST /aps/evaluations/{evaluationId}/scenarios` 改善方案重评 | 评估版本快照 | `test_evaluation_scenario_snapshot_and_mes_push_idempotency` |
| FR-09 | `GET/POST /aps/orders`、`POST /aps/orders/pool-edit` | 生产订单、顺序、急单标识 | 计划池查询/创建/维护测试 |
| FR-10 | `/aps/orders/{id}/lock`、排程锁定齐套门禁 | 订单锁定状态 | 锁定条件与排程过滤 |
| FR-11 | `/aps/schedule-runs` | 算法运行、排产版本、任务 | CP-SAT 多工序测试 |
| FR-12 | 版本任务查询、采纳 | 正式/候选版本 | 排程采纳测试 |
| FR-13 | `/schedule-versions/{id}/tasks` | 排产任务 | 原型甘特数据接口 |
| FR-14 | `/aps/tasks/{id}/adjust` | 任务调整预览 | 人工调整测试 |
| FR-15 | `/aps/tasks/{id}/rollback` | 调整审计 | 撤销测试 |
| FR-16 | `/aps/rolling-versions`、MES 实绩 | 滚动版本、执行实绩 | 滚动接口 |
| FR-17 | `/aps/risks`、风险关闭 | 风险、处置状态 | 排程冲突写风险 |
| FR-18 | `/integration/mes/push` | 推送批次、任务状态、重复批次结果 | MES 推送运行验证、重复批次幂等验证 |
| FR-19 | `/integration/mes/receipts`、`/mes/events` | 正式版本/批次/任务回执、事件幂等、执行事实 | 任务关联、数量/时间校验、重复事件/回执日志实现 |
| FR-20 | `/integration/logs`、`/aps/audit` | 接口/操作审计 | 接口日志写入测试 |

## 外部接口

| 编号 | 当前接口 | 方向 |
|---|---|---|
| IF-01 | `/integration/erp/orders/sync` | ERP → APS |
| IF-02 | `/integration/erp/customers/sync` | ERP → APS |
| IF-03 | `/integration/erp/products/sync` | ERP → APS |
| IF-04 | `/integration/erp/routes/sync` | ERP → APS |
| IF-05 | `/integration/erp/material-readiness/sync` | ERP → APS |
| IF-06 | `/integration/erp/resources/sync` | ERP/MES → APS |
| IF-07 | `/integration/erp/calendar/sync` | ERP/MES → APS |
| IF-08 | `/integration/mes/events` | MES → APS |
| IF-09 | `/integration/mes/device-events` | MES/设备 → APS |
| IF-10 | `/integration/mes/receipts` | MES → APS |
| IF-11 | `/integration/mes/push` | APS → MES |
| IF-12 | `/integration/mes/push` 携带版本/幂等键 | APS → MES |
| IF-13 | `/integration/aps/risk-writeback` | APS → ERP/MES |
| IF-14 | `/integration/logs`、`/aps/audit` | APS → 审计查询 |
| IF-15 | `/aps/evaluations/{orderId}/run` | 工作台 → APS |
| IF-16 | `/aps/orders` | 工作台 → APS |
| IF-17 | `/aps/schedule-runs` | 工作台 → APS |
| IF-18 | `/aps/schedule-versions/compare`、`/adopt` | 工作台 → APS |
| IF-19 | `/aps/tasks/{id}/adjust` | 工作台 → APS |
| IF-20 | `/aps/rolling-versions` | 工作台 → APS |
| IF-21 | `/aps/rules/{id}/publish`、`/rules/compare` | 工作台 → APS |
| IF-22 | `/integration/logs` | 工作台 → APS |

## 验证命令

```bash
PYTHONPATH=backend python -m pytest backend/tests -q
python -m compileall -q backend/app
for f in js/*.js; do node --check "$f"; done
```

补充运行接口：`GET /api/v1/aps/rolling-comparison` 提供计划/实绩/待滚动数量；`POST /api/v1/aps/tasks/{taskId}/pause` 和 `/resume` 提供暂停/恢复状态闭环。

进入排程的订单必须先在计划池锁定且物料齐套；已排产、已下发和已完成订单不能直接解锁。MES 推送按“正式版本 + 批次号”幂等，空批次也写入日志并可安全重试；改善方案重评会保存父评估与方案快照。
统一规划契约与结果校验：`PlanningSnapshot/PlanningTask/ScenarioPolicy/SolverResult` 对应排程、滚动、评估和改善场景；`ConstraintValidator` 覆盖资源、工装、时间和固定任务校验；当前阶段不改变旧 CP-SAT 求解结果。
