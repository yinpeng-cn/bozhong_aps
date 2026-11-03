# 博众 ERP（金蝶云·星空）工艺路线接口访问说明

## 1. 服务器信息

| 项目 | 值 |
|---|---|
| 系统地址 | `http://61.130.146.6:8086/k3cloud/` |
| 数据中心 ID | `666ef0bbb991ee` |
| 数据中心编号 | `001` |
| 数据中心名称 | 博众文化用品 |
| ERP 版本 | `7.6.2171.1` |
| 语言 | `2052`（中文简体） |

## 2. 登录信息

以下内容属于敏感凭据，请勿提交到 Git、前端代码或公开文档。

| 项目 | 值 |
|---|---|
| 用户名 | `${K3_USERNAME}` |
| 应用 ID | `${K3_APP_ID}`（如现场接口需要） |
| 应用密钥 | `${K3_APP_SECRET}`（如现场接口需要） |
| 登录密码 | `${K3_PASSWORD}` |

> 建议立即更换管理员密码和应用密钥，并改用专用 API 账号。

## 3. 接口调用方式

该服务器的 `LoginByAppSecret` 地址返回“服务不存在”，实际可用的是 K3Cloud 内部 ServiceFacade 接口。

### 3.1 登录

```http
POST http://61.130.146.6:8086/k3cloud/Kingdee.BOS.ServiceFacade.ServicesStub.User.UserService.ValidateLoginInfo.common.kdsvc
Content-Type: text/json
```

请求体中的关键参数：

```json
{
  "ap0": "",
  "ap1": "{\"Username\":\"<K3_USERNAME>\",\"Password\":\"<K3_PASSWORD>\",\"AcctID\":\"<K3_DBID>\",\"Lcid\":2052,\"AuthenticateType\":1,\"ValidationCode\":\"\",\"EncyptType\":1,\"PasswordIsEncrypted\":false,\"AuthSign\":\"HTML5\",\"EntryRole\":\"html5\"}",
  "nonce": "",
  "v": "1.0",
  "format": "1",
  "sign": "",
  "compressed": false,
  "useragent": "KD.HTML5.GZIP",
  "clientinfo": "{}",
  "forminfo": "{}"
}
```

登录成功的判断：

```json
{
  "LoginResultType": 1,
  "Context": {
    "UserToken": "...",
    "SessionId": "...",
    "DBid": "666ef0bbb991ee"
  }
}
```

### 3.2 建立 HTML5 会话

```http
POST http://61.130.146.6:8086/k3cloud/Kingdee.BOS.ServiceFacade.ServicesStub.User.UserService.BuildSessionWithHtml5.common.kdsvc
Content-Type: text/json
```

参数：

```json
{
  "ap0": "<Context.UserToken>",
  "ap1": "{}"
}
```

保存返回的 `KDSVCSessionId`，后续请求必须带请求头：

```http
kdservice-sessionid: <KDSVCSessionId>
```

## 4. 查询接口 ExecuteBillQuery

```http
POST http://61.130.146.6:8086/k3cloud/Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.ExecuteBillQuery.common.kdsvc
Content-Type: text/json
kdservice-sessionid: <KDSVCSessionId>
```

`ap0` 是查询 JSON 字符串：

```json
{
  "FormId": "ENG_BOM",
  "FieldKeys": "FID,FNumber,FName",
  "FilterString": [
    {
      "Left": "(",
      "FieldName": "FNumber",
      "Compare": "67",
      "Value": "4010000003802",
      "Right": ")",
      "Logic": "0"
    }
  ],
  "OrderString": "",
  "TopRowCount": 0,
  "StartRow": 0,
  "Limit": 10
}
```

注意：`FilterString` 必须是数组，不能传空字符串。

## 5. 读取整张 BOM（推荐获取工艺路线）

工艺路线是 BOM 的自定义明细实体，使用 `View` 比 `ExecuteBillQuery` 更容易获取完整结构。

```http
POST http://61.130.146.6:8086/k3cloud/Kingdee.BOS.WebApi.ServicesStub.DynamicFormService.View.common.kdsvc
Content-Type: text/json
kdservice-sessionid: <KDSVCSessionId>
```

参数：

```json
{
  "ap0": "ENG_BOM",
  "ap1": "{\"Id\":\"682088\"}"
}
```

也可以按 BOM 编码查看：

```json
{
  "ap0": "ENG_BOM",
  "ap1": "{\"Number\":\"4010000003802\"}"
}
```

## 6. 工艺路线数据位置和字段

返回结果路径：

```text
Result.Result.T_ENG_BOMgxmx
```

工艺路线明细字段：

| 字段 | 含义 |
|---|---|
| `Seq` | 工序顺序 |
| `F_ywzc_gxid.Number` | 工序编码 |
| `F_ywzc_gxid.Name` | 工序名称 |
| `F_ywzc_fz` | 分子 |
| `F_ywzc_fm` | 分母 |
| `F_ywzc_gytxt` | 工艺要求 |
| `F_ywzc_gywzh` | 工序位置号 |
| `F_ywzc_gdsh` | 工序单价 |
| `F_ywzc_gxjg` | 工序加工费 |

## 7. 已验证的 BOM 和工序

| BOM 项目 | 值 |
|---|---|
| BOM 编码 | `4010000003802` |
| BOM 内码 | `682088` |
| 物料名称 | `KRG10038S-2` |
| 工艺路线明细实体 | `T_ENG_BOMgxmx` |
| 工序数量 | 7 |

工序依次为：

```text
1. A1  印刷4色对开
2. B1  覆膜1
3. M   工艺-浮雕
4. J   压痕
5. 0082 制袋
6. 1002 穿绳子
7. 1003 装PP袋
```

## 8. 常见错误

| MsgCode | 含义 |
|---:|---|
| 1 | 上下文丢失，需要重新登录/建立会话 |
| 2 | 没有权限 |
| 4 | 服务异常 |
| 5 | 单据标识为空 |
| 8 | 参数格式错误 |
| 9 | 字段不存在 |
| 10 | 未找到数据 |

如果 `ExecuteBillQuery` 查询自定义明细字段返回 MsgCode 9，优先使用 `View` 获取完整单据，再从 `Result.Result.T_ENG_BOMgxmx` 读取工艺路线。
