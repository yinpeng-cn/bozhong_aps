# Bozhong APS Backend

博众 APS 排程系统后端。工程分层遵循《博众APS排程系统开发规范.md》，使用 FastAPI + SQLAlchemy 2 + PostgreSQL。

## 本地数据库

- 数据库：`bozhong_schema`
- 默认连接：`postgresql+psycopg://ling@localhost:5432/bozhong_schema`
- 配置：复制 `env/.env.example` 为 `env/.env.dev` 后按环境修改

## 启动

```bash
cd backend
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8001
```

## 已实现业务接口

接口前缀均为 `/api/v1`，除健康检查和登录外需要 `Authorization: Bearer <accessToken>`：

- `POST /auth/login`、`POST /auth/logout`
- `GET/POST /aps/orders`、`POST /aps/orders/{orderId}/lock`
- `GET /aps/customers`、`/products`、`/resources`、`/routes`
- `GET /aps/rules`、`POST /aps/rules/{ruleId}/publish`
- `POST /aps/evaluations/{orderId}/run`、`GET /aps/evaluations`
- `POST /aps/schedule-runs`
- `GET /aps/schedule-versions`
- `GET /aps/schedule-versions/{versionId}/tasks`
- `POST /aps/schedule-versions/{versionId}/adopt`
- `POST /aps/rolling-versions`
- `GET /aps/risks`、`GET /aps/audit`
- `POST /integration/mes/events`、`GET /integration/logs`

接口契约以 OpenAPI 为准，启动服务后访问 `/docs`。

## 排程实现说明

排程接口使用 OR-Tools CP-SAT：主排程和滚动排程共享 `app/scheduling/constraint_model.py` 的工装解析、序列转换时间和硬约束语义；设备、工装实例均使用 `NoOverlap`，同订单工序和跨订单同设备任务均使用 sequence-dependent setup 约束，日历按资源 `c_timezone` 解释。返回 `optimal`、`feasible`、`infeasible`、`timeout` 或 `failed`，并保存算法运行、目标值和冲突摘要。承诺评估对加班/委外不再人为缩短标准工时，只有数据库中存在相应能力时才会判定可行。

ERP 订单同步支持 `batchId`、新增/更新计数和接口日志；MES 回执按事件幂等键处理；人工调整先返回冲突预览，保存后写入操作审计，撤销通过反向记录恢复。
