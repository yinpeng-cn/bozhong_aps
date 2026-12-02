# 博众 APS 生产排程系统

本项目独立开发，参考 basic_framework 的代码目录组织与开发规范，保留现有业务实现和账号登录方式。

## 代码目录

```text
backend/
  app/
    api/                       # API 路由
    config/                    # 配置加载
    db/                        # 数据库会话
    schemas/                   # 请求和响应结构
    services/                  # 业务规则
    scheduling/                # 排程算法
    main.py                    # FastAPI 入口
    security.py                # 现有登录认证
  integrations/node-red/       # 金蝶源适配器与同步流程
  sql/                        # 数据库结构和必要初始化
  env/                        # 本地运行配置
  requirements.txt
  run_dev.sh
frontend/
  index.html                  # 页面入口
  js/                         # 页面交互与接口调用
  css/                        # 页面样式
  assets/templates/           # 页面使用的导入模板
```

## 本地启动

在项目根目录执行：

```bash
python3 -m pip install -r backend/requirements.txt
bash backend/run_dev.sh
```

运行配置为 `backend/env/.env.dev`。页面地址：<http://127.0.0.1:8001/prototype/>；接口文档：<http://127.0.0.1:8001/docs>。

需要金蝶同步时，安装 Node-RED 后执行：

```bash
bash backend/integrations/node-red/run_local.sh
```

## 第三方读取滚动计划和设备能力

两个接口共用公网基础地址和滚动计划的只读账号。通过 `POST /api/v1/auth/login` 提交 JSON 对象 `{"username":"账号","password":"密码"}`，将响应中的 `accessToken` 用于后续查询。已有有效令牌可直接复用。

```bash
curl --fail --silent --show-error "$APS_BASE_URL/api/v1/aps/device-capabilities" \
  -H "Authorization: Bearer $APS_TOKEN"
```

`GET /api/v1/aps/device-capabilities` 一次返回当前可见设备，响应由设备数 `total` 和设备列表 `items` 组成。`GET /api/v1/aps/schedule-results` 一次返回排产版本和排产任务。

| 设备字段 | 含义 |
| --- | --- |
| `sequence` | 默认台账顺序中的序号，从 1 开始。对接时用设备编码关联记录。 |
| `deviceCode`、`deviceName` | 完整设备编码、设备名称 |
| `status` | 开机、关机、维修 |
| `workshop` | 所属车间，未绑定时为“待配置” |
| `supportedSize` | `unit` 为 mm，`label` 与页面显示一致。长、宽、高的边界使用 `lengthMin/Max`、`widthMin/Max`、`heightMin/Max`。省略的边界表示该方向不限，全部省略时显示“不限尺寸”。 |
| `processes` | 完整工序数组，每项含编码 `code`、名称 `name`、优先级 `priority`。0 表示未设优先级。历史记录只有名称且无法确定编码时，编码为 `null`。无工序时返回 `[]`。 |

升级现场库先执行 `backend/sql/049_device_capability_view.sql`。迁移首次按现有排产版本读取角色及其范围初始化“设备与能力查询”权限，之后可在权限管理中单独调整。

macOS 上的 Cloudflare Quick Tunnel 转发至本机只读代理，再由代理访问正在运行的 APS 后端（8001）。在项目根目录执行以下命令可启动一个新的临时入口。隧道进程输出的 HTTPS 地址即为两个接口共用的 `APS_BASE_URL`。重建 Quick Tunnel 后需向调用方更新地址。

```bash
gateway_dir="$HOME/Library/Caches/bozhong-aps-external"
install -d -m 700 "$gateway_dir" "$gateway_dir/empty"
install -m 600 deploy/cloudflared/readonly-macos.conf "$gateway_dir/readonly.conf"
/usr/sbin/httpd -d "$gateway_dir" -f "$gateway_dir/readonly.conf" -t &&
  /usr/sbin/httpd -d "$gateway_dir" -f "$gateway_dir/readonly.conf" -k start
cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:18091
```

使用 Nginx 的现场可在既有域名上应用 `deploy/nginx/aps-public-readonly.conf.example` 中的路径规则。

## 开发约定

- 页面、样式和交互集中放在 `frontend/`，API 请求通过现有客户端封装。
- 后端路由放在 `app/api/`，业务规则放在 `app/services/`，排程计算放在 `app/scheduling/`。
- 集成适配器放在 `backend/integrations/`，数据库变更放在 `backend/sql/`。
- 地址和账号从运行配置读取，业务数据通过后端接口维护。
- 仓库只保留业务代码、必要资源和本地启动说明。

## 权限与数据范围

- 首次部署或升级时执行 `backend/sql/042_acl_permission_management.sql`（执行前备份数据库）。迁移可重复执行，不引入 Alembic，也不包含权限有效期字段。
- 已执行过 042 的环境继续执行 `backend/sql/043_acl_scope_hardening.sql`。043 幂等补齐 MES 补偿接口归属字段和接口范围过滤，并修正计划管理员审批/风险处理权限及接口运维的下发权限；新环境按 042 → 043 顺序执行。
- 已执行过工艺/ERP 同步的环境还要执行 `backend/sql/044_route_process_manual_override.sql`。044 为工艺主档增加人工维护标记，恢复已保存的人工节拍，修正带千分位的“件/小时”解析，并隔离旧版缺少输入快照的候选排程；新环境按迁移文件顺序执行。
- 设备工艺绑定节拍升级执行 `backend/sql/045_resource_process_takt.sql`。设备能力页面维护每台设备绑定工序的标准节拍、单位和准备时间；产品排产工艺按订单对应的变体和工序维护标准节拍及准备时间。已维护的工序节拍用于计算加工分钟数（剩余数量 × 60 ÷ 每小时产量），每道厂内任务另外预留工序准备时间。缺少工序配置时沿用原有设备绑定和工时。
- 设备级加班班次升级执行 `backend/sql/046_shift_device_overtime.sql`。班次模板可按车间选择一台或多台真实设备并配置额外时间段；滚动排程、主排程和评估共用同一设备日历约束，未选设备仍按标准班次计算。
- 工艺变体升级执行 `backend/sql/048_order_route_variants.sql`。订单绑定的变体保存独立工序顺序和配置，其他订单使用最新标准配置。历史排程保留原订单工序引用。
- 工序委外升级执行 `backend/sql/047_outsource_milestones.sql`，支持提前期为零的委外交接。排程读取订单关联工艺变体的加工方式、委外提前期、日承接能力和单次上限。可委外先比较整张计划的厂内交期，必须委外直接按设置的自然日提前期排，实际发出和回厂在订单的委外任务中确认。
- 权限默认拒绝。系统管理员、计划管理员、业务/销售、生产管理、接口运维五个角色及权限目录由迁移初始化；现有 `user-admin` 保持可登录并获得兼容角色授权。
- 角色、用户、权限目录、权限矩阵和数据范围管理接口位于 `/api/v1/aps/permissions/catalog`、`/api/v1/aps/roles`、`/api/v1/aps/users` 和 `/api/v1/aps/permission-matrix`。后端接口强制校验数据库中的全部启用角色，JWT 中的单个角色仅用于旧页面展示。
- 范围绑定维护接口为 `/api/v1/aps/scope-bindings`，本人业务订单由 `/api/v1/aps/orders/{order_id}/business-owners` 显式维护；人工调整通过 `/api/v1/aps/tasks/{task_id}/adjustment-requests` 申请，再由 `/api/v1/aps/tasks/adjustment-requests/{request_id}/approve` 或 `reject` 处理。
- 权限、角色、用户、范围绑定、订单归属及人工调整申请/审批变更写入 `t_aud_log_operation_log`；订单归属、客户、车间和接口范围由 ACL 范围绑定表过滤。

## 全量同步与版本采纳

- 数据库升级包含 `backend/sql/039_sync_adoption_integrity.sql`。
- Node-RED 将完整 ERP 快照提交到 `POST /api/v1/integration/erp/full-sync`，请求包含 `batchId`、`sourceUpdatedAt`、`ordersComplete: true` 和 `entities` 数组集合。所有实体在同一事务内合并；任一实体失败则整批回滚。增量数据不能标记为完整快照。
- 全量同步保留 APS 排程、执行实绩和人工物料确认；源端不再提供的订单退出计划池，历史记录继续保留。同批次同内容可重试，内容冲突或旧快照返回 409。旧 `/erp/full-reset` 已停用，返回 `FULL_RESET_DISABLED`，不删除数据。
- 进入“生产计划池”时会自动触发一次 K3 全量同步，并通过 `GET /api/v1/integration/erp/sync-status` 等待整批快照提交完成后再读取订单列表；不再用固定等待时间猜测同步是否完成。同步失败时保留上次已提交的计划池数据并提示用户。页面上的“同步 ERP 订单”按钮使用同一等待链路。
- 候选生成时保存正式计划、订单和执行事实基线。采纳时基线已变化返回 `CANDIDATE_BASELINE_STALE`；旧候选没有基线时返回 `CANDIDATE_BASELINE_MISSING`。这两类结果仍可预览，重新预排后再采纳。

## MES 派工与回执

- `POST /api/v1/integration/mes/push` 仍接收 `scheduleVersionId`、可选 `batchId` 和 `taskIds`。同一批次只对应一个任务集合，修改集合返回 `MES_BATCH_PAYLOAD_CONFLICT`；任务不属于该版本返回 422。不同批次包含已确认任务时，只发送其中的新任务，返回逐任务结果。
- 发送前持久保存任务预留、原始载荷和补偿记录。并发下发、同批次重试和服务异常退出后重试都复用原记录。MES 需按任务的 `idempotencyKey` 去重；补偿保留首次发送的键和载荷。
- 超时、5xx、无效响应或状态查询为空均不能证明 MES 未接收，不立即再次 POST。已有下发记录的任务通过现有补偿入口核对；仅状态查询明确返回任务 `failed`、`rejected` 或 `not_received` 时才重试该任务，已确认任务跳过。
- `POST /api/v1/integration/mes/receipts` 接受原下发边界的迟到回执，包括已归档版本。不同回执事件可从拒绝推进到接收成功；相同幂等键不能改变内容。需要执行 `backend/sql/040_mes_receipt_progression.sql`；升级会给缺少补偿记录的历史失败/未确认派工补齐原批次的核对入口，不重新发送任务。
- 接收成功是持久事实，迟到失败不会覆盖它；派工确认只将待下发任务推进到已派工，保留开工、暂停、完工和取消状态。订单状态按该正式版本的全部工序汇总，历史版本回执不覆盖当前订单状态。


## MES 报工接入

- 部署先执行 `backend/sql/041_mes_report_openapi.sql`。将 `MES_REPORT_OPENAPI_URL`、`MES_REPORT_OPENAPI_APPKEY` 和 `MES_REPORT_OPENAPI_SECRET` 配在服务进程的环境变量中；本地也可放在 Git 忽略的 `backend/env/.env.mes.local`。SK 仅用于后端签名。未配置 OpenAPI 地址时继续兼容旧 `NODERED_MES_ACTUAL_TRIGGER_URL`。
- “滚动计划 → 手动同步报工”需要 `MES_PUSH` 写权限。配置 OpenAPI 后，该按钮分页拉取无业务筛选的 MES 报工明细；完整读取成功后才更新缺失状态。部分 MES 部署会忽略分页参数并重复返回首批数据，系统会暂存已返回的明细并保留历史记录的在场状态，页面会明确提示“分页未生效”，避免把未返回的数据误标为缺失。空结果不生成实绩；上游 HTTP、业务或分页错误不改变已导入的记录。
- MES 当前未返回稳定明细 ID、APS 任务 ID 或实际报工时间。按报工单号、工单 ID、物料 ID、工序 ID 合并未变明细；同组重复或内容变化标记冲突，不自动计量。点“核对入账”，选择工单、物料和工序匹配的已下发任务，并填写实际报工时间。使用现有执行事件入账，沿用数量、完成冻结与事务校验；重复确认同一条不会重复计量。没有匹配任务或没有报工的任务仍待确认。
- `POST /api/v1/integration/mes/events` 与兼容入口 `/api/v1/integration/mes/device-events` 共用执行事件处理。开工 `started`、报工 `report`、完工 `completed`、暂停 `paused` 和废品 `scrap` 必须指定 `taskId`、带时区的 `eventTime`，任务须属于正式或已归档版本且存在原下发记录。候选任务返回 409 `MES_TASK_VERSION_INVALID`，无下发记录返回 409 `MES_TASK_NOT_DISPATCHED`。回执未到但已有持久下发预留的任务可接收先到的执行事件；原版本归档后仍接收其有效迟到实绩。
- 可选的 `scheduleVersionId`、`batchId`、`orderId`、`orderProcessId`、`resourceId`、`resourceCode` 必须与原任务/下发边界一致。两个入口共享 `eventId`、`idempotencyKey` 的去重范围；同键同内容重试返回 `duplicate: true`，内容冲突返回 409。事件写入、完成冻结、订单状态及派工确认在同一事务提交。
- `reportQuantity`、`goodQuantity`、`scrapQuantity` 为有限非负数，最多6位小数，上限 `999999999999.999999`。未给报工数量时取良品与废品之和；两者之和不能超过报工量，累计数量不能超过计划。NaN、无穷大、负数和不合法精度返回 422 `MES_QUANTITY_INVALID`，累计超量返回 `MES_QUANTITY_EXCEEDS_PLAN`；已有计划或累计实绩异常时返回 409 `MES_STORED_QUANTITY_INVALID`，不自动修改历史数据。
- 设备故障 `device_fault` 和恢复 `device_recovered` 必须关联有效设备，并分别保存故障/恢复状态；生产完工通过统一完成处理更新任务和订单。两个入口保留现有“报工剩余量不超过300默认完成”的规则，记录的实际完成数量保持原值。
