# 数据库设计通用规范

> **规范编号**: GEN-DB-DESIGN-v1
> **版本**: v1
> **生效日期**: 2025-05-15
> **适用范围**: 跨项目通用，不限具体数据库产品（PostgreSQL / SQLite / MySQL 等）
> **定位**: 本文件是数据库对象命名与结构设计的通用标准协议。具体项目的建表清单和完整 DDL 由项目级设计文件承载，但必须符合本协议。

---

## 1. 对象命名规范

### 1.1 对象类型前缀

| 前缀 | 对象类型 | 示例 |
|---|---|---|
| `t` | 表 Table | `t_gov_bse_tenant` |
| `v` | 视图 View | `v_rc_bse_result_status` |
| `p` | 存储过程 Procedure | `p_fp_train_fingerprint` |
| `f` | 函数 Function | `f_fp_calc_dtw_distance` |

### 1.2 对象全名结构

```
{类型前缀}_{模块缩写}_{属性缩写}_{实体名}
  │          │          │          │
  │          │          │          └── 实体名（snake_case，如 tenant / device / result）
  │          │          └── 属性缩写（见 §3，如 bse / cfg / log / evt）
  │          └── 模块缩写（见 §2，由项目自行定义并登记）
  └── t / v / p / f
```

### 1.3 模块缩写

模块缩写由**模块名称的英文语义**派生，不使用数字编号。每个项目启动时应登记模块缩写表（见项目级设计文件），确保全局唯一、见名知义。

示例：

| 模块名 | 缩写 | 来源 |
|---|---|---|
| 治理基础层 | `gov` | **Gov**ernance |
| 本地资产与缓存管理 | `la` | **L**ocal **A**sset |

### 1.4 属性缩写

| 缩写 | 含义 | 适用场景 |
|---|---|---|
| `bse` | base | 基础主数据表（权威对象） |
| `rec` | record | 记录/日志表（事件记录、审计记录、操作日志） |
| `cfg` | config | 配置表（策略配置、授权配置） |
| `idx` | index | 索引/映射表（资源索引、对象引用映射） |
| `rel` | relation | 关系表（实体间多对多关联） |
| `snap` | snapshot | 快照表（状态快照、指标快照） |
| `log` | log | 日志表（接入日志、传输日志） |
| `evt` | event | 事件表（异常事件、降级事件） |
| `ver` | version | 版本表（指纹版本、策略版本） |
| `stg` | staging | 暂存/缓冲表（待投递队列、待补传队列） |
| `gw` | gateway | 网关表（接入消息、上传会话） |

> 属性缩写表可按需扩展。项目级设计文件中如需新增缩写，应在该文件中登记并注明语义。

---

## 2. 字段命名规范

### 2.1 类型前缀

| 前缀 | SQL 类型 | 说明 | 示例字段名 |
|---|---|---|---|
| `c_` | varchar / text / char | 字符型 | `c_tenant_id`、`c_device_name` |
| `n_` | integer / bigint / numeric / decimal / smallint | 数字型 | `n_status`、`n_file_size_bytes` |
| `d_` | datetime / date / timestamp | 日期时间型 | `d_create_time`、`d_effective_time` |
| `b_` | boolean | 布尔型 | `b_service_enabled` |
| `j_` | jsonb / json | JSON 型 | `j_enabled_services` |
| `f_` | float / double precision | 浮点型 | `f_dtw_distance` |
| `v_` | vector(N) | 向量型（pgvector 原生类型，非 JSONB） | `v_embedding` |

### 2.2 特殊字段后缀

| 后缀 | 含义 | 示例 |
|---|---|---|
| `_id` | 业务标识（外部传入或应用生成的字符串/数字） | `c_tenant_id`、`c_device_id` |
| `_seq` | 自增序列（数据库生成，SERIAL/BIGSERIAL/AUTOINCREMENT） | `n_record_seq` |
| `_time` | 日期时间字段 | `d_create_time`、`d_event_time` |
| `_time_ms` | Unix 毫秒时间戳（bigint） | `n_event_time_ms` |
| `_enabled` | 布尔开关 | `b_service_enabled` |
| `_status` | 状态字段 | `c_device_status` |
| `_version` | 版本字段 | `c_fingerprint_version` |
| `_ref` | 引用字段（指向另一个实体的标识） | `c_object_ref` |
| `_sha256` | SHA-256 校验值（64 位十六进制） | `c_checksum_sha256` |
| `_cnt` | 计数字段 | `n_download_cnt` |
| `_bytes` | 字节数字段 | `n_file_size_bytes` |

### 2.3 字段全名结构

```
{类型前缀}_{业务含义}[_{特殊后缀}]
```

示例拆解：

| 字段名 | 拆解 |
|---|---|
| `c_tenant_id` | varchar + tenant + _id（业务标识） |
| `n_record_seq` | integer + record + _seq（自增序列） |
| `d_create_time` | datetime + create + _time |
| `b_service_enabled` | boolean + service + _enabled |
| `j_enabled_services` | jsonb + enabled_services |

---

## 3. 索引规范

### 3.1 命名规则

```
idx_u_{表名简写}_{字段简写}      唯一索引（采用全小写）
idx_{表名简写}_{字段简写}        普通索引
```

### 3.2 表名简写

取表全名中去除前缀和分隔符的关键段拼合。示例：

| 表全名 | 表名简写 |
|---|---|
| `t_gov_bse_tenant` | `govbsetenant` |
| `t_la_cfg_service_auth` | `lacfgsvcauth` 或 `lasvcauth`（过长时可截取核心段） |
| `t_rc_bse_result` | `rcbseresult` |

### 3.3 索引规则

1. **关系型业务主表优先单字段唯一索引**（`n_record_seq`）；时序型 hypertable 或存在明确业务语义的复合键（如 `n_record_seq, d_event_time`）允许联合唯一索引，需在 DDL 注释中说明原因
2. 唯一索引名称采用全小写
3. 索引命名总长度建议不超过 63 字符
4. `_id` 结尾的业务标识字段 → 建唯一索引
5. 外键关联字段 → 建普通索引
6. 按时间区间查询的字段 → 建普通索引
7. JSONB 字段按内部 key 查询 → 建 GIN 索引（PostgreSQL）或对应数据库的等效索引

---

## 4. 全局约束

### 4.1 必须遵守

| 规则 | 说明 |
|---|---|
| 不建主键 | 不使用 PRIMARY KEY 约束，以唯一索引替代 |
| 不建外键 | 不使用 FOREIGN KEY 约束，关联完整性由应用层保证 |
| `_seq` vs `_id` | 数据库自增字段后缀使用 `_seq`（如 `n_record_seq`）；业务标识字段后缀使用 `_id`（如 `c_tenant_id`）。两者语义不同，不可混用 |
| 时间双字段 | 每条记录至少包含 `d_create_time`。需要精确排序或跨系统时间比较的场景，补充 `n_xxx_time_ms`（bigint Unix 毫秒） |
| 布尔字段 `b_` | 统一使用 `b_` 前缀，开关类字段使用 `_enabled` 后缀 |
| 唯一索引策略 | 关系型业务主表优先使用单字段唯一索引；时序 hypertable 或明确业务复合键允许联合唯一索引，并需在 DDL 注释说明原因 |

### 4.2 建议遵守

| 规则 | 说明 |
|---|---|
| 索引不跨模块 | 每个模块的表索引只建在本模块范围内 |
| 表头注释 | 每个 DDL 块使用 `/* Table: {表名} */` 格式的注释 |
| 模块缩写登记 | 项目启动时登记全量模块缩写表，后续新增模块先登记后建表 |
| 属性缩写扩展 | 如需新增属性缩写，在项目级设计文件中登记并注明语义 |

---

## 5. 建表模板

### 5.1 关系型（通用）

```sql
/*==============================================================*/
/* Table: t_{module}_{attr}_{entity}                             */
/* Module: {模块名称}                                            */
/* Description: {表用途描述}                                     */
/*==============================================================*/
drop table if exists t_{module}_{attr}_{entity};
create table t_{module}_{attr}_{entity}
(
   n_record_seq         {自增类型} not null,
   c_{entity}_id        varchar(64) not null,
   c_{entity}_name      varchar(128),
   ...（业务字段）...
   d_create_time        {时间类型} not null default {当前时间},
   d_update_time        {时间类型}
);
create unique index idx_u_{表名简写}_id on t_{module}_{attr}_{entity}(c_{entity}_id);
create index idx_{表名简写}_{字段简写} on t_{module}_{attr}_{entity}({索引字段});
```

### 5.2 时序型（标记说明）

时序型数据库（如 TimescaleDB）在使用本规范时需额外遵守：

1. 表名和字段名仍遵循本规范 §1-§2
2. 必须包含至少一列 `d_xxx_time` 类型字段作为 hypertable 分区列
3. hypertable 创建语句（`SELECT create_hypertable(...)`）放在 CREATE TABLE 之后
4. 索引规则仍适用，但时序表通常以 `(d_time, c_device_id)` 联合索引为常用查询模式
5. 具体分区策略（按天/按小时/chunk 大小）由项目级设计文件定义

### 5.3 向量型（标记说明）

向量型数据库（如 pgvector）在使用本规范时需额外遵守：

1. 表名和字段名仍遵循本规范 §1-§2
2. 向量列使用 `v_` 前缀，类型为 `vector(N)`（`v_embedding vector(256)`），非 JSONB
3. 向量索引（IVFFlat / HNSW）的创建语句放在 CREATE TABLE 之后
4. 向量索引命名格式: `idx_{表名简写}_{字段简写}_ivf` 或 `idx_{表名简写}_{字段简写}_hnsw`
5. 具体索引类型（IVFFlat vs HNSW）和参数（lists/probes/m/ef_construction）由项目级设计文件定义

---

## 6. 数据库脚本文件命名规范

### 6.1 编号段约定

| 编号段 | 类型 | 用途 | 命名状态 |
|---|---|---|---|
| `001-099` | 结构类脚本 | schema / extension / index 等结构定义 | 延续现有编号与命名风格 |
| `100-199` | DML 数据操作脚本 | insert / delete / update，包括最小种子数据、基础字典、规则数据 | 使用新命名方式 |
| `200-299` | patch 修复脚本 | 数据修复、补丁、迁移修正、历史数据补齐 | 使用新命名方式 |

说明：

1. `001-099` 编号段用于结构类 SQL，已有项目脚本可继续沿用原命名，避免无意义重命名造成引用断裂。
2. `100-199` 编号段用于可重复执行或明确受控的数据变更脚本。脚本内容应尽量具备幂等性，例如 PostgreSQL 使用 `on conflict do nothing` / `on conflict do update`。
3. `200-299` 编号段用于带修复语义的 patch，不应替代常规初始化脚本；patch 文件应在注释中说明适用版本、修复目标和回滚建议。

### 6.2 DML 与 patch 新命名格式

新命名格式：

```text
{编号}_{类型}_{范围}_{动作}_{主题}.sql
{编号}_{类型}_{范围}_{动作}_{主题}.sh
```

字段说明：

| 字段 | 说明 | 示例 |
|---|---|---|
| `编号` | 三位编号，按 §6.1 编号段分配 | `101`、`201` |
| `类型` | 脚本类型 | `dml`、`patch` |
| `范围` | 项目或侧别缩写 | `dc`、`edge`、`comm` |
| `动作` | 主要动作或对象域 | `ins`、`upd`、`del`、`dm` |
| `主题` | snake_case 业务主题 | `mini_seed_data`、`seed_data` |

示例：

```text
101_dml_dc_ins_mini_seed_data.sql
101_dml_dc_ins_mini_seed_data.sh
201_patch_dc_dm_seed_data.sql
201_patch_dc_dm_seed_data.sh
```

### 6.3 SQL 与 shell 配对规则

1. 具体数据库内容必须写在 `.sql` 文件中；`.sh` 只作为执行入口，负责环境变量、Docker Compose、数据库连接、目标库选择和错误处理。
2. 同一脚本的 `.sql` 与 `.sh` 必须保持同编号、同类型、同范围、同动作、同主题，仅扩展名不同，便于通过文件名快速定位执行入口和 SQL 内容。
3. `.sh` 不应内嵌大段 SQL；允许包含少量探测 SQL，例如表数量检查、extension 检查、幂等执行前置判断。
4. 若某个 SQL 不需要 shell 包装，也应优先保留同名 `.sh` 占位或在 README 中说明执行方式，避免无人值守流程无法发现执行入口。

---

## 7. 时间字段约定

| 约定 | 说明 |
|---|---|
| 时区 | 所有时间字段统一使用 **UTC** |
| 紧凑格式（应用层） | `YYYYMMDDHHMMSSsss`（17 位数字），用于日志和人工阅读 |
| 毫秒时间戳（数据库） | `n_xxx_time_ms`（bigint，Unix 毫秒），用于代码排序和超时计算 |
| 双字段 | 同一时刻在记录中同时保存 `d_xxx_time`（datetime）和 `n_xxx_time_ms`（bigint），两者表达同一时刻 |
| 创建时间 | 每条记录必须含 `d_create_time`，默认值为数据库当前时间 |

---

## 8. 字段类型速查

### PostgreSQL

| 规范前缀 | PostgreSQL 类型 | 说明 |
|---|---|---|
| `c_` (≤N) | `varchar(N)` | 定长或短文本 |
| `c_` (长文本) | `text` | 不限长文本 |
| `n_` (32位整数) | `integer` | |
| `n_` (64位整数) | `bigint` | Unix 毫秒、文件大小 |
| `n_` (精确小数) | `numeric(P,S)` | |
| `n_` (自增) | `bigserial` | `n_record_seq` |
| `d_` | `timestamp` | 日期时间 |
| `b_` | `boolean` | |
| `j_` | `jsonb` | JSON 文档 |
| `f_` | `double precision` | 浮点 |
| `v_` | `vector(N)` | 向量（pgvector 扩展） |

### SQLite

| 规范前缀 | SQLite 类型 | 说明 |
|---|---|---|
| `c_` | `varchar(N)` / `text` | SQLite 类型宽松 |
| `n_` (整数) | `integer` | |
| `n_` (长整数) | `bigint` | |
| `d_` | `datetime` | |
| `b_` | `boolean` | SQLite 无原生 bool，用 integer 0/1 |
