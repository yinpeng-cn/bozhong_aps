# 强制齐套预计到料时间验证

运行 `python3 integration/postman/material-arrival/verify_local.py`，输入本地登录凭据；也可用环境变量`APS_LOCAL_VERIFY_PASSWORD`提供密码。令牌仅存在临时0600环境文件并在完成后删除。

该脚本只向不存在的验证订单发送两个无效请求，断言必填/带时区校验返回422及明确错误码，不写真实订单。此CLI对422返回1，即使两条断言均通过；脚本同时核对断言输出与HTTP状态。CLI的`--body @file`在本机曾把JSON作为multipart文件发送，因此使用subprocess参数数组直接传递JSON正文。

正向保存、审计、撤销、详情回显及实际三类排程使用`backend/tests/test_material_arrival_policy.py`；通过`APS_GRADE_TEST_DATABASE_URL`显式启用随机私有schema测试。测试创建空表结构而不复制业务行。
