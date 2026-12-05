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

首次启动时从 `backend/env/.env.example` 复制一份 `backend/env/.env.dev`，填入本地数据库和接入配置。页面入口为 <http://127.0.0.1:8001/prototype/>，接口文档在 <http://127.0.0.1:8001/docs>。

需要金蝶同步时，安装 Node-RED 后执行：

```bash
bash backend/integrations/node-red/run_local.sh
```

## RK 升级到 v1.0.3

在 RK 的仓库克隆目录执行以下命令。

```bash
git fetch origin lj refs/tags/v1.0.2:refs/tags/v1.0.2 +refs/tags/v1.0.3:refs/tags/v1.0.3
git switch --detach v1.0.3
sudo bash deploy/rk-update.sh v1.0.3
```

脚本使用 `/etc/bozhong-aps/backend.env` 的数据库配置做备份。首次升级到 `v1.0.3` 时执行迁移 050。同版更新跳过迁移 050，并执行可重复运行的迁移 051、052。脚本还会更新新版本涉及的 Node-RED 项目函数。客户环境配置和 Node-RED 凭据文件继续由原服务目录管理。备份目录会在运行时打印，其中的 `database.dump` 是更新前的快照。

用 `sudo bash deploy/rk-update.sh --rollback` 回退最近一次成功升级的程序和流程。数据库保留已执行的迁移和升级后的业务数据。

## 第三方读取滚动计划和设备能力

两个接口共用公网基础地址和滚动计划的只读账号。通过 `POST /api/v1/auth/login` 提交 JSON 对象 `{"username":"账号","password":"密码"}`，将响应中的 `accessToken` 用于后续查询。已有有效令牌可直接复用。

两个 GET 接口共用 `page`、`page_size` 和 `search`。默认返回第 1 页，每页 20 条；`page_size` 可设为 1–100。搜索使用一个关键词，按字面匹配子串，忽略首尾空白和英文大小写。省略关键词可浏览账号有权查看的全部匹配记录。

| 接口 | 每条记录 | 可搜索字段 |
| --- | --- | --- |
| `/api/v1/aps/device-capabilities` | 一台设备，返回在 `items` 中 | 设备编码、名称、所属车间、设备状态（开机、关机、维修） |
| `/api/v1/aps/schedule-results` | 一条排产任务，返回在 `tasks` 中；`versions` 附带本页任务所属的版本 | 版本 ID、编号、类型及状态，任务 ID，订单 ID、工单号、销售单号、产品编码，车间、设备编码及名称、工序编码及名称 |

两者都返回 `page`、`pageSize`、`total`（搜索后可见的记录总数）和 `totalPages`。原来依赖一次请求读取全量的调用方，请按相同关键词及每页条数，从第 1 页读到 `totalPages`。无匹配时总页数为 0；页码超出末页时列表为空，仍返回实际总数。

```bash
curl --fail --silent --show-error --get "$APS_BASE_URL/api/v1/aps/device-capabilities" \
  -H "Authorization: Bearer $APS_TOKEN" \
  --data-urlencode 'search=印刷' --data 'page=1' --data 'page_size=20'

curl --fail --silent --show-error --get "$APS_BASE_URL/api/v1/aps/schedule-results" \
  -H "Authorization: Bearer $APS_TOKEN" \
  --data-urlencode 'search=MO-102' --data 'page=1' --data 'page_size=20'
```

排程响应中的 `taskCount` 等于 `total`，`versionCount` 为所有匹配任务涉及的不同版本数。同一版本的任务可跨页，合并版本时按 `c_schedule_version_id` 去重。需要单独列出版本（含可见的空版本）可使用 `GET /api/v1/aps/schedule-versions`。

| 设备字段 | 含义 |
| --- | --- |
| `sequence` | 默认台账顺序中的序号，从 1 开始。对接时用设备编码关联记录。 |
| `deviceCode`、`deviceName` | 完整设备编码、设备名称 |
| `status` | 开机、关机、维修 |
| `workshop` | 所属车间，未绑定时为“待配置” |
| `supportedSize` | `unit` 为 mm，`label` 与页面显示一致。长、宽、高的边界使用 `lengthMin/Max`、`widthMin/Max`、`heightMin/Max`。省略的边界表示该方向不限，全部省略时显示“不限尺寸”。 |
| `processes` | 完整工序数组，每项含编码 `code`、名称 `name`、优先级 `priority`。0 表示未设优先级。历史记录只有名称且无法确定编码时，编码为 `null`。无工序时返回 `[]`。 |

手动升级时，先备份数据库并记录当前应用、金蝶适配器和 Node-RED 流版本。按编号执行至 `backend/sql/052_exclude_completed_orders_from_schedule.sql`，然后依次发布后端、金蝶适配器、生产同步流和前端。适配器使用 Node-RED 本次请求的 APS 令牌读取稳定行标识，令牌需具备主数据同步权限。RK 默认访问 `http://127.0.0.1:8010`，自定义环境可用 `APS_BASE_URL` 覆盖。核对全量与增量日志的 `identityReview`、完工明细及原 MES 批次后再恢复自动作业。回退时保留同步、报工、回执与迁移新增的列和表，逐批核对在途派工。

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
- 设备工艺绑定节拍升级执行 `backend/sql/045_resource_process_takt.sql`。设备能力页面维护每台设备绑定工序的标准节拍、单位和准备时间。产品排产工艺按订单对应的变体和工序维护标准节拍及准备时间。已维护的工序节拍用于计算加工分钟数（剩余数量 × 60 ÷ 每小时产量）。同一设备连续生产同产品、同尺寸、同工序且可沿用工装时，后一单的准备时间为 0。缺少工序配置时沿用原有设备绑定和工时。
- 设备级加班班次升级执行 `backend/sql/046_shift_device_overtime.sql`。班次模板可按车间选择一台或多台真实设备并配置额外时间段；滚动排程、主排程和评估共用同一设备日历约束，未选设备仍按标准班次计算。
- 工艺变体升级执行 `backend/sql/048_order_route_variants.sql`。订单绑定的变体保存独立工序顺序和配置，其他订单使用最新标准配置。历史排程保留原订单工序引用。
- 工序委外升级执行 `backend/sql/047_outsource_milestones.sql`，支持提前期为零的委外交接。排程读取订单关联工艺变体的加工方式、委外提前期、日承接能力和单次上限。APS 和滚动排程先按累计延期最少、整批尽早完成的规则建立同批计划，再在累计延期和最长单笔延期都不增加的条件下争取减少迟交明细。同一明细多道工序只计一次。可委外工序在确认委外前按厂内产能排，迟交时在风险异常提示加班或委外。必须委外及已确认的委外数量按设置的自然日提前期排，实际发出和回厂在订单的委外任务中确认。
- 权限默认拒绝。系统管理员、计划管理员、业务/销售、生产管理、接口运维五个角色及权限目录由迁移初始化；现有 `user-admin` 保持可登录并获得兼容角色授权。
- 角色、用户、权限目录、权限矩阵和数据范围管理接口位于 `/api/v1/aps/permissions/catalog`、`/api/v1/aps/roles`、`/api/v1/aps/users` 和 `/api/v1/aps/permission-matrix`。后端接口强制校验数据库中的全部启用角色，JWT 中的单个角色仅用于旧页面展示。
- 范围绑定维护接口为 `/api/v1/aps/scope-bindings`，本人业务订单由 `/api/v1/aps/orders/{order_id}/business-owners` 显式维护；人工调整通过 `/api/v1/aps/tasks/{task_id}/adjustment-requests` 申请，再由 `/api/v1/aps/tasks/adjustment-requests/{request_id}/approve` 或 `reject` 处理。
- 权限、角色、用户、范围绑定、订单归属及人工调整申请/审批变更写入 `t_aud_log_operation_log`；订单归属、客户、车间和接口范围由 ACL 范围绑定表过滤。

## 全量同步与版本采纳

- 数据库升级包含 `backend/sql/039_sync_adoption_integrity.sql`。
- Node-RED 将完整 ERP 快照提交到 `POST /api/v1/integration/erp/full-sync`，请求包含 `batchId`、`sourceUpdatedAt`、`ordersComplete: true` 和 `entities` 数组集合。所有实体在同一事务内合并；任一实体失败则整批回滚。增量数据不能标记为完整快照。
- 全量同步保留 APS 排程、执行实绩和人工物料确认；源端不再提供的订单退出计划池，历史记录继续保留。同批次同内容可重试，内容冲突或旧快照返回 409。旧 `/erp/full-reset` 已停用，返回 `FULL_RESET_DISABLED`，不删除数据。
- 进入生产计划池直接读取已提交的订单。点击“同步 ERP 订单”时，前端向 `POST /api/v1/integration/erp/k3/full-sync?scope=orders` 发起订单刷新。金蝶仍完整读取 180 天活单窗口并核对需跟踪明细的明确终态；新订单、更换产品、数量变化或缺少产品主档时，同批读取相关 BOM 和工艺。已有订单的其余主数据由定时同步更新。日历同步和未指定 `scope` 的全量触发仍读取完整基础资料。
- 页面按批次轮询 `GET /api/v1/integration/erp/sync-status`，事务提交后再刷新。成功批次的 `syncScope` 表示实际执行的范围（`orders` 或 `full`），`elapsedSeconds` 为手动批次耗时。上线时同步更新后端、前端、金蝶适配器和手动 Node-RED 流程 `k3cloud_to_aps_sequential_flow.json`。
- 候选生成时保存正式计划、订单和执行事实基线。采纳时基线已变化返回 `CANDIDATE_BASELINE_STALE`；旧候选没有基线时返回 `CANDIDATE_BASELINE_MISSING`。这两类结果仍可预览，重新预排后再采纳。

## MES 派工与回执

- `POST /api/v1/integration/mes/push` 仍接收 `scheduleVersionId`、可选 `batchId` 和 `taskIds`。同一批次只对应一个任务集合，修改集合返回 `MES_BATCH_PAYLOAD_CONFLICT`；任务不属于该版本返回 422。不同批次包含已确认任务时，只发送其中的新任务，返回逐任务结果。
- 发送前持久保存任务预留、原始载荷和补偿记录。并发下发、同批次重试和服务异常退出后重试都复用原记录。MES 需按任务的 `idempotencyKey` 去重；补偿保留首次发送的键和载荷。
- 超时、5xx、无效响应或状态查询为空均不能证明 MES 未接收，不立即再次 POST。已有下发记录的任务通过现有补偿入口核对；仅状态查询明确返回任务 `failed`、`rejected` 或 `not_received` 时才重试该任务，已确认任务跳过。
- `POST /api/v1/integration/mes/receipts` 接受原下发边界的迟到回执，包括已归档版本。不同回执事件可从拒绝推进到接收成功；相同幂等键不能改变内容。需要执行 `backend/sql/040_mes_receipt_progression.sql`；升级会给缺少补偿记录的历史失败/未确认派工补齐原批次的核对入口，不重新发送任务。
- 接收成功是持久事实，迟到失败不会覆盖它；派工确认只将待下发任务推进到已派工，保留开工、暂停、完工和取消状态。订单状态按该正式版本的全部工序汇总，历史版本回执不覆盖当前订单状态。


## MES 报工接入

- 智能排程按滚动规则同时计算新单和当前正式计划的待执行任务。已下发而未开工的任务如有变动，正式版本生效后按原 MES 任务号发送新版时段，并分别记录新版回执。

- “滚动计划 → 报工明细”逐笔查看 APS 已入账的报工日志，包含历史版本的原始记录。“同步 MES 报工”拉取来源明细，并打开 MES 报工核对清单。
- 部署先执行 `backend/sql/041_mes_report_openapi.sql`。将 `MES_REPORT_OPENAPI_URL`、`MES_REPORT_OPENAPI_APPKEY` 和 `MES_REPORT_OPENAPI_SECRET` 配在服务进程的环境变量中；本地也可放在 Git 忽略的 `backend/env/.env.mes.local`。SK 仅用于后端签名。未配置 OpenAPI 地址时继续兼容旧 `NODERED_MES_ACTUAL_TRIGGER_URL`。
- “滚动计划 → 手动同步报工”需要 `MES_PUSH` 写权限。配置 OpenAPI 后，该按钮分页拉取无业务筛选的 MES 报工明细；完整读取成功后才更新缺失状态。部分 MES 部署会忽略分页参数并重复返回首批数据，系统会暂存已返回的明细并保留历史记录的在场状态，页面会明确提示“分页未生效”，避免把未返回的数据误标为缺失。空结果不生成实绩；上游 HTTP、业务或分页错误不改变已导入的记录。
- MES 当前未返回稳定明细 ID、APS 任务 ID 或实际报工时间。按报工单号、工单 ID、物料 ID、工序 ID 合并未变明细；同组重复或内容变化标记冲突，不自动计量。点“核对入账”后按工单、物料、工序和可核对的销售单号匹配有效任务。正式版本可核对入账，已归档版本须有有效原派工记录。接口未提供实际报工时间时记录入账时间。重复确认只返回原事件。
- `POST /api/v1/integration/mes/events` 与兼容入口 `/api/v1/integration/mes/device-events` 共用执行事件处理。开工 `started`、报工 `report`、完工 `completed`、暂停 `paused` 和废品 `scrap` 必须指定 `taskId`、带时区的 `eventTime`，任务须属于正式或已归档版本且存在原下发记录。候选任务返回 409 `MES_TASK_VERSION_INVALID`，无下发记录返回 409 `MES_TASK_NOT_DISPATCHED`。回执未到但已有持久下发预留的任务可接收先到的执行事件；原版本归档后，订单行仍有效且余量尚未拆排时，原派工任务仍可接收迟到实绩。
- 可选的 `scheduleVersionId`、`batchId`、`orderId`、`orderProcessId`、`resourceId`、`resourceCode` 必须与原任务/下发边界一致。两个入口共享 `eventId`、`idempotencyKey` 的去重范围；同键同内容重试返回 `duplicate: true`，内容冲突返回 409。执行事件、任务执行锁和派工确认在同一事务提交。
- `reportQuantity`、`goodQuantity`、`scrapQuantity` 为有限非负数，最多6位小数，上限 `999999999999.999999`。未给报工数量时取良品与废品之和；两者之和不能超过本次报工量。普通报工允许超产，实报照实累计，可滚动数量最低为零。废品事件仍执行累计数量上限。非法数字或精度返回 422 `MES_QUANTITY_INVALID`。
- 设备故障 `device_fault` 和恢复 `device_recovered` 必须关联有效设备。
- 金蝶明细状态 5 同步成功后，该行退出当前计划、派工选择和报工。随后首次送达的生产报工返回 409，不新增实绩或计算余量。已入账事件按原幂等键和内容重放只返回确认。完工前的实报量、历史计划和原派工回执可查询。
- 金蝶明细仍有效时，MES 完成事件只记录实绩。计划 500 件、已报 200 件时，符合手动拆排条件的任务可以重排剩余 300 件。
