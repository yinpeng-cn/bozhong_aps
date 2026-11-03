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

## 开发约定

- 页面、样式和交互集中放在 `frontend/`，API 请求通过现有客户端封装。
- 后端路由放在 `app/api/`，业务规则放在 `app/services/`，排程计算放在 `app/scheduling/`。
- 集成适配器放在 `backend/integrations/`，数据库变更放在 `backend/sql/`。
- 地址和账号从运行配置读取，业务数据通过后端接口维护。
- 仓库只保留业务代码、必要资源和本地启动说明。
