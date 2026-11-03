# APS 生产数据同步流

`aps_production_sync_flow.json` 是可直接导入 Node-RED 的标准流，包含：

- 每周日 02:00 全量同步；
- 每 2 小时的第 5 分钟增量同步；
- 源系统地址、APS 地址、认证信息和路径均使用环境变量；
- 每批数据生成 `batchId`，增量请求携带上次成功同步时间；
- 将源系统返回的标准化实体拆分后调用 APS ERP 同步接口；
- 将 MES 报工事件、设备事件逐条发送到幂等接口，将 MES 回执按正式版本和回执批次发送；
- 任一实体接口返回非 2xx 时标记本批失败，不推进增量时间。

源系统全量/增量读取使用 GET URL 参数传递模式和 `since` 时间，读取节点忽略注入消息体，避免把 `full`/`incremental` 字符串作为查询体造成 Node-RED `Invalid payload`。

## K3Cloud 适配器

`k3cloud_source_adapter.py` 是本项目的 K3Cloud 源适配器。它按
`K3Cloud_工艺路线接口访问说明.md` 使用 `ValidateLoginInfo` 登录，再调用
`BuildSessionWithHtml5` 建立会话，并通过 `kdservice-sessionid` 调用
`ExecuteBillQuery`/`View`。除 BOM 的 `T_ENG_BOMgxmx` 外，适配器还读取
`ENG_Route.RouteOperSeq.RouteOperDetail`，从其中的 `WorkCenterId` 建立真实工作中心和工序可做设备关系；工序标准工时只读取 K3 的 `Activity1Qty`（按 `Activity1UnitID.Number` 换算为分钟），缺少或为零时保留 0，并标记 `K3_STANDARD_TIME_MISSING`，不会使用 `LeadTime` 或虚构默认工时。
当前租户的 `PRD_MO.FCustId` 为空，订单客户由 `FSaleOrderNo` 关联的
`ZC_SCBOS_SCXQD` 销售需求单读取；表单和字段可通过
`K3_FORM_SALES_DEMAND`、`K3_SALES_DEMAND_FIELDS` 覆盖。若订单仍无法解析客户，适配器会跳过这类无法落到 APS 订单模型的内部半成品单，并在 `sourceDiagnostics.unmappedCustomerOrders` 中保留清单；不会写入 `K3-DEFAULT` 之类的本地伪客户。
缺少标准工时的真实工序仍会写入路线和工序主数据，方便实施人员在 APS 前端补录；排程引擎看到 0 分钟时会以 `ROUTE_DURATION_MISSING` 阻断排产，不会把它当成可排工序。
APS 的唯一落库口径是 `n_standard_duration` = 分钟/工单，`c_duration_unit=minute`。K3 的 `Activity1Qty` 会依据 `Activity1UnitID.Number` 显式换算为分钟；前端仍可按“件/小时”输入标准节拍，但保存时转换为分钟并把来源单位写入工序约束，排程引擎只读取落库分钟值。
可选的资源和日历主表由 `K3_FORM_RESOURCE`、`K3_FORM_CALENDAR` 及字段环境变量指定；表单不存在或无权限时实体为空，APS 页面会保留缺失数据门禁，不生成演示设备或班次。适配器提供：

```text
GET /api/aps/production/full
GET /api/aps/production/incremental?since=<ISO-8601>
```

运行前在 Node-RED 运行环境（或其绑定的密钥管理服务）注入
`K3_BASE_URL`、`K3_DBID`、`K3_USERNAME`、`K3_PASSWORD` 和 `SOURCE_TOKEN`。
适配器只读取进程环境变量，不再从项目文档回读账号或密码；`SOURCE_TOKEN`
同时由 Node-RED 请求头发送，适配器会拒绝没有该令牌的请求。这样金蝶认证凭据
始终留在同步侧，APS 前端和 APS 后端都不会接触。适配器会读取生产订单、产品 BOM、
`T_ENG_BOMgxmx` 工艺路线、库存并转换为本流的 `entities` 契约。K3 当前未返回设备和生产日历时，适配器保持 `resources`/`calendar` 为空，不能用演示数据冒充现场数据。

K3 BOM 可能存在相同显示编码的多个单据；适配器在 APS 传输层为重复编码追加产品编码后缀，原始 K3 编码仍保存在同步批次和路线数据中。

现场全量联试使用 `k3cloud_to_aps_sequential_flow.json`。该流会等待每个 APS
实体接口返回 2xx 后才发送下一个实体，顺序固定为全量清理、客户、产品、路线、设备、日历、班次模板、订单、库存、齐套，避免齐套明细先于订单落库。需要将 `SOURCE_BASE_URL` 指向适配器、将 `APS_BASE_URL` 指向本地 APS，并通过 `APS_TOKEN` 注入 APS 登录令牌。
全量流在第一步调用 `/api/v1/integration/erp/full-reset`，以明确的
`K3CLOUD_FULL_REPLACE` 标记清除带 ERP 来源时间的旧业务快照，再按顺序写入 K3 返回的实体；客户主档保留并通过 upsert 更新名称、编码，避免删除 APS 人工维护的客户等级；来源时间为空的 APS 实施数据（设备、日历、APS 补录工序和区域）会保留，避免已从 K3 删除的订单或主数据残留同时误删现场配置。前端“同步 ERP 订单”按钮只调用
`/api/v1/integration/erp/k3/full-sync` 触发 Node-RED，不再直接写订单同步接口。

流同时提供 Node-RED HTTP 管理入口 `POST /api/k3/full-sync`，用于前端触发。APS
后端通过 `NODERED_K3_TRIGGER_URL`（默认 `http://127.0.0.1:1880/api/k3/full-sync`）转发触发请求；该入口只负责受理，实际读取 K3、重置快照和写 APS 均在 Node-RED 顺序流中执行。

滚动计划页的“手动同步报工”按钮调用 `POST /api/mes/actual-sync`。该入口复用增量源数据流，要求源系统返回真实 `mesEvents`/`mesDeviceEvents`/`mesReceipts` 后再逐条写入 APS；按钮本身不提交完成数量，也不生成报工数据。入口同样校验 `NODERED_TRIGGER_TOKEN`，受理成功只表示 Node-RED 已开始读取 MES，最终完成量以 APS 收到并校验通过的 MES 事件为准。

## Node-RED 环境变量

| 变量 | 示例 | 说明 |
| --- | --- | --- |
| `SOURCE_BASE_URL` | `https://erp.example.com` | 客户 ERP/金蝶接口根地址 |
| `SOURCE_FULL_PATH` | `/api/aps/production/full` | 全量数据接口路径 |
| `SOURCE_INCREMENTAL_PATH` | `/api/aps/production/incremental` | 增量数据接口路径 |
| `SOURCE_TOKEN` | 由部署密钥管理注入 | Node-RED → K3 适配器共享令牌 |
| `APS_BASE_URL` | `http://127.0.0.1:8001` | APS 服务地址 |
| `APS_TOKEN` | 由 APS 部署生成 | APS 服务令牌 |
| `NODERED_TRIGGER_TOKEN` | 由部署密钥管理注入 | APS → Node-RED 触发入口令牌 |
| `MES_BASE_URL` / `MES_API_TOKEN` | 由现场 MES 配置提供 | 真实 MES 读取地址与令牌；未配置时不得伪造报工数据 |
| `SYNC_RETRY_COUNT` | `3` | 源系统和 APS 实体接口的最大重试次数 |
| `SYNC_RETRY_BASE_MS` | `1000` | 重试初始退避毫秒数，按指数退避，最高 30 秒 |
| `SYNC_BATCH_TIMEOUT_MS` | `300000` | 批次等待全部实体完成的最长时间 |

源接口返回统一结构：

```json
{
  "sourceUpdatedAt": "2026-10-24T10:00:00+08:00",
  "entities": {
    "customers": [],
    "products": [],
    "routes": [],
    "toolChangeover": [],
    "materialReadiness": [],
    "materialInventory": [],
    "resources": [],
    "calendar": [],
    "orders": [],
    "mesEvents": [],
    "mesDeviceEvents": [],
    "mesReceipts": []
  }
}
```

MES 回执还必须在源响应顶层提供 `scheduleVersionId` 和 `mesReceiptBatchId`。这两个值分别对应 APS 当前正式版本和 MES 原始下发批次；缺少任一值时，流会直接告警并停止本批，避免把回执写入错误版本。

`mesEvents` 和 `mesDeviceEvents` 按事件逐条发送，依靠事件自身的 `eventId` 或 `idempotencyKey` 去重；`mesReceipts` 按批次发送，接口会校验未知任务、重复任务、版本边界和任务状态。

实体字段必须按 `backend/data_templates` 和 OpenAPI 接口字段映射提供。Node-RED 只负责调度、拆分、传输和失败停止，不在流中猜测客户业务字段。

导入后仍需执行现场 CSV 校验、隔离库回放和 ERP/MES 联试；Node-RED 成功返回不等于正式上线验收通过。

认证边界固定为三段：Node-RED/适配器使用 K3 账号调用金蝶；Node-RED 使用
`APS_TOKEN` 调用 APS 写入接口；APS 后端使用 `NODERED_TRIGGER_TOKEN` 调用
Node-RED 触发入口。浏览器只携带 APS 登录会话，不能提交 K3 用户名、密码、应用
密钥或数据中心密钥。

## APS 独立试用模式

试用阶段可以不配置现场 MES 地址和令牌。客户可以通过 APS 前端录入设备、工序、标准工时和日历；执行实绩仍通过滚动计划页的“手动同步报工”触发 Node-RED 读取 MES，APS 不直接录入或生成完成数量。没有 MES 配置时按钮会明确提示外部同步未配置，不能用演示数量替代真实报工事实。

## 失败处理

- 源系统读取失败和 APS 实体写入失败都会自动重试，次数由 `SYNC_RETRY_COUNT` 控制。
- 重试使用指数退避；达到上限后生成 `syncAlert`，并保留批次号、实体、状态码和实际重试次数。
- 批次在 `SYNC_BATCH_TIMEOUT_MS` 内未完成全部实体会生成超时告警，不推进 `lastSuccessAt`。
- 只有全部实体成功完成时才推进 `lastSuccessAt`；失败批次下次增量同步仍从上一次成功时间开始，避免漏数。

## 生产订单业务状态筛选（2026-11-02）

PRD_MO 按明细业务状态 FStatus 筛选，排除 5=完工、6=结案、7=结算；计划、计划确认、下达、开工及其他非终态继续导入。FDocumentStatus 是单据审核状态，已审核/已审批本身不构成排除条件。

源适配器在查询时使用 FBillType.FNumber = 'SCDD031_SYS' AND FStatus NOT IN ('5','6','7')，仅导入“直接入库-包装普通生产”，并在生成订单时再次检查单据类型与业务状态。向 Node-RED 提供 businessStatus、businessStatusName、documentStatus；缺少 FStatus 时整批报错，不以审核状态替代。源端筛选在 Limit 之前执行，本改动不扩大查询上限，也不实现分页/真增量。

两份流程均在发送订单实体前过滤终态，同时移除这些订单的本批齐套明细。APS 接收端保留同口径校验，防止直接调用绕过筛选。可从源响应 sourceDiagnostics.orderStatusFilter 和流程 msg.orderStatusFilter 查看筛选统计；源查询已经排除的行数不会计入 excludedAfterQuery。

现存订单不因部署本筛选而自动清理。直接接收终态订单的 APS 接口仍可将已有订单标为 source_excluded、隐藏计划池展示并保留历史。源端已经过滤的终态不会再发送，不能依靠此次筛选自动清理旧库。手工全量入口原有 full-reset 会删除排程等业务结果，不能为应用筛选而直接触发。

部署需重载 Node-RED 流程并重启 K3 源适配器；后端也需加载更新的接收校验。仓库内测试使用离线状态样例及本地模拟 HTTP，不连接金蝶，不写现有业务库。


## 物料名称与单据类型补充（2026-11-02）

物料名称取 PRD_MO 的 FMaterialId.FName（如 TXKRM0687S-32），物料编码取 FMaterialId.FNumber，规格取 FMaterialId.FSpecification。名称可能是英文型号，生产计划池和工艺关联订单优先显示源名称；编码继续保留为关联键。

单据类型取 FBillType.FNumber / FBillType.FName；本租户只读查询与既有订单样例确认 SCDD031_SYS 对应“直接入库-包装普通生产”。该条件与业务状态排除条件在源端一起执行，早于 Limit。订单载荷增加 billTypeCode、billTypeName；源响应 sourceDiagnostics.orderBillTypeFilter 记录规则及本地二次排除数量。两份 Node-RED 流程和接收门禁按类型编码复核；只有名称时按目标名称判断，缺少类型字段的旧 API 载荷保持兼容。此字段不替换 APS 自有的 orderType（普通订单等分类）。源适配器缺少类型字段时整批报错。

## 工艺路线显示名称（2026-11-02）

路线主键、编码和工序关联保持源值。路线显示名称使用 ENG_BOM 的 BOMUSE（用途）＋GROUP.Name（BOM 分组），例如“通用＋礼品袋”。本租户 99=通用；其他用途枚举保留源编码，不猜测中文含义。缺少用途或分组时明确显示“未维护用途/未维护分组”。同步载荷保留 bomId、bomNumber、bomUseCode、bomUseName、bomGroupCode、bomGroupName；现有 routes/sync 与 routes API 将这些字段保存在 j_route_data。页面保存工时/变体时继续保留这些字段。

## 客户默认等级与排程（2026-11-02）

源适配器的 customers[].customerGrade 固定输出 C。APS 的 customers/sync 对新客户统一初始化 C，即使源端传入其他等级也不直接采纳；重复导入只更新客户身份资料及源时间，保留 APS 维护的 S/A/B/C 和等级生效时间。空等级补 C。full-reset 保留客户主档，随后按源数据 upsert，保证手动全量导入也不丢等级；因此已从 ERP 移除的客户主档不会由 full-reset 自动删除。

订单导入时从客户主档取得等级。订单列表、主排程、滚动排程和承诺评估均使用客户当前等级，主档不存在时才以订单快照兜底。现有 CP-SAT 目标保留 S=500、A=300、B=200、C=100 的加权完工时间；等级越高，在其他条件相同时越优先。全部为 C 时没有等级差异；需要时在 APS 客户等级设置中调整即可。设备、工装、工序、班次等硬约束继续生效，不承诺等级绝对优先于所有其他排程目标。

已有环境执行 backend/sql/035_customer_grade_defaults.sql，仅补齐空客户等级和配置默认值；已有 S/A/B/C 及历史订单、排程和评估快照不批量改写。部署本改动不需要执行 ERP 全量同步或重新排产。

## 生产类型与计划时间更新（2026-11-02，替代上文仅包装口径）

按客户最新确认，半成品为主，同时保留包装生产：接收 SCDD03_SYS（直接入库-半成品普通生产）及 SCDD031_SYS（直接入库-包装普通生产），仍排除 FStatus 5/6/7。两份流程与后端使用同一范围。具体车间按工艺路线确定，不能把所有半成品任务归到同一个车间。

FPlanStartDate → plannedStartTime → d_erp_plan_start_time；FPlanFinishDate → plannedFinishTime → d_erp_plan_finish_time，同时写入 customerDueTime/d_customer_due_time。无时区金蝶时间按 Asia/Shanghai 解释，保留源小时、分、秒；缺少或非法计划完工时间会明确报错，不回退成导入当天。源时间与导入更新时间继续独立。

接收端保存 c_erp_bill_type_code/name，计划池展示完整日期和时分，详情可查计划开工、计划完工及单据类型；跨年交期不再拼接当前年份。已有环境先执行 backend/sql/036_order_erp_plan_times.sql。迁移不自动用 now() 回填业务时间，必须从对应源单明细重新读取。


## 订单最低数量（2026-11-02）

每条生产订单明细按 `FQty` / `orderQuantity >= 500` 导入，500保留；小数量订单及其齐套明细不向APS转发。源查询、适配器、两份Node-RED和后端同步均校验。`sourceDiagnostics.orderQuantityFilter`与Node-RED的`orderStatusFilter.quantityExcludedCount`可检查数量筛选。APS保留既有历史记录，但低于500的订单不再进入计划池与新排程。
