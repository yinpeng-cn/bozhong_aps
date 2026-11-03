# 博众 APS 生产排程系统

第一版代码基线，包含前端工作台、FastAPI 后端、PostgreSQL 数据结构、OR-Tools 排程算法及 Node-RED / 金蝶同步适配器。

## 目录

- `index.html`、`js/`、`css/`：前端工作台。
- `backend/app/`：业务接口、集成接收与排程算法。
- `backend/sql/`：数据库建表与迁移脚本。
- `backend/tests/`：后端及前端行为回归。
- `integration/node-red/`：同步流程、金蝶源适配器与启动脚本。
- `integration/postman/`、`postman/`：本地接口验证与模拟环境。
- `设计与交付/`：接口数据字典、实施记录和脱敏交接文档。

## 本地启动

1. 按 [后端说明](backend/README.md) 安装依赖，并按 [部署说明](backend/DEPLOY.md) 初始化 PostgreSQL 数据库及迁移。
2. 仓库按交付要求包含当前 `backend/env/.env.dev` 本地配置及原始账号交接文档。迁移到其他机器时按部署环境调整数据库连接和集成配置；也可从 `.env.example` 建立新配置。
3. 执行 `bash backend/run_dev.sh`。
4. 浏览器打开 `http://127.0.0.1:8001/prototype/`；接口说明为 `http://127.0.0.1:8001/docs`。

Node-RED 与金蝶源适配器的配置见 [同步说明](integration/node-red/README.md)。

## 交付资料

- [项目交接文档（含账号配置）](设计与交付/博众APS项目交接文档_20261102_含账号配置.md)
- [脱敏交接参考版](设计与交付/博众APS项目交接文档_20261102_仓库版.md)
- [接口数据字典](设计与交付/接口数据字典.md)
- [已知问题与上线条件](设计与交付/已知问题与上线条件.md)

仓库按交付要求包含本地配置及真实凭据文档。运行日志、数据库备份和全部 ERP 原始导出未纳入；保留的两个查询样例用于离线回归。恢复业务现场还需要单独迁移数据库。

## 版本

`master` 和 `lj` 从同一份第一版提交开始，Git 标签为 `第一版`。
