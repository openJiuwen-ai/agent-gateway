---
id: S_01_user_plane_auth
title: 企业版用户面认证与准入规约
type: S
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [enterprise, channel_manager/web, extensions/runtime_management_extension]
files: [agent_gateway/enterprise/user_plane_auth/__init__.py, agent_gateway/enterprise/user_plane_auth/enabled.py, agent_gateway/enterprise/user_plane_auth/user_plane_gate.py, agent_gateway/channel_manager/web/web_http_dispatch.py, agent_gateway/channel_manager/web/web_channel_app.py]
---

# 企业版用户面认证与准入规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_01 / user_plane_auth |
| 关联模块 | `agent_gateway/enterprise/user_plane_auth`（判定）；`agent_gateway/channel_manager/web`（HTTP 与 WS 入口）；`agent_gateway/extensions/runtime_management_extension`（Agent 准入） |
| 最近一次修订日期 | 2026-12-30 |
| 关联 feature | [F_20261205_1754_enterprise_user_plane_auth](../../features/F_20261205_1754_enterprise_user_plane_auth.md) |
| 设计依据 | [D-20261205-1646-enterprise-user-plane-auth](../../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |

本规约定义企业版用户面的认证、声明身份对账、实例准入在 Gateway 入口上的契约：哪些请求要经过判定，按什么顺序判定，每种结果对客户端意味着什么。判定规则与 user-backend（jiuwenswarm-web-server）相同。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** 用户面请求的启用条件、经过判定的入口、判定顺序、每种结论的状态码与关闭码、依赖故障的语义、所需的配置，以及 Agent 准入对组织归属的核对。
- **本规约不管：** 身份中心自身的会话签发与校验（agent-runtime 的 identity_center）；Manager 库视图 `user_access_instance_grant` 的发布（Manager Server）；Agent 资源的判定规则（`agent_authorization.py`，除组织归属外不变）；AgentOS 场景的 IAM 认证与个人版。

### 1.2 术语与适用条件

- **用户面**：企业版用户经 user-backend 访问 Gateway 的请求路径。user-backend 转发首段为 `api`、`gateway-api`、`file-api`、`share-api` 的路径，其中 `gateway-api/x` 改写为 `api/x`。
- **启用条件**：`JIUWENSWARM_EDITION=enterprise` 且 `GATEWAY_AGENT_CLIENT_MODE=runtime`（`user_plane_enabled`）。其余部署不经过本规约的任何判定，沿用原有认证。企业版部署模式为 `off` 时 Gateway 不在 runtime 模式，同样不启用。
- **凭据**：`Authorization` 请求头的值；没有时取 cookie `openjiuwen_user_access_token`，组成 `Bearer <值>`。两处都没有即视为没有凭据。
- **声明值**：客户端在请求头 `X-User-Id` / `X-Group-Id` / `X-Bot-Id`、query 的 `user_id` / `group_id` / `bot_id`、JSON 正文的同名字符串字段里给出的身份。声明值只用于核对，不作为身份来源。文件接口和轨迹接口只在 JSON 正文声明的大小不超过 64 KiB 时读取正文；更大的正文（例如文件上传）由处理函数按它自己的大小上限读取，其中的身份字段不参与核对。

## 2. 不变量

1. 启用后，每个经过判定的请求都以身份中心返回的用户为身份；客户端声明的 `user_id` 永远不会被直接采用。
2. 同一个身份字段的声明值不唯一时拒绝；声明的用户与认证出的用户不一致时拒绝；声明的组织不在用户的组织列表里时拒绝。组织列表是认证得出的用户所属的组织；用户不属于任何组织时，列表里只有占位组织 `__none__`，与 user-backend 相同。
3. 实例准入每次判定都读取 Manager 库，不做缓存。撤销授权对下一次判定生效。
4. 身份中心或 Manager 库没有给出可用结果时，既不放行也不按拒绝处理：HTTP 返回 503，WS 握手拒绝，已建立的连接关闭。
5. 启用用户面认证而配置不完整，或连接超时大于 `GATEWAY_IDENTITY_CENTER_TIMEOUT` 时，进程不启动。
6. 未启用时，本规约涉及的入口、错误码和关闭码都不出现。
7. 同一请求只判定一次。一次请求里需要多步处理的入口（例如会话实时订阅先查元信息、再建立订阅）共用第一次的结论。
8. 通过判定后，身份的作用域只含认证出的 `user_id` 和经过核对的 `group_id`、`bot_id`。请求里的 `gateway_id` 没有可供核对的依据，不写入身份，也不补进请求元数据。
9. 身份中心的会话校验结果不缓存，每次判定和每条上行消息的复核都发起一次请求；连接池随门禁实例复用，不要求每次调用重新建立连接。

## 3. 接口契约

### 3.1 经过判定的入口

| 入口 | 判定位置 | 说明 |
| --- | --- | --- |
| `/api/v1` 下的 Web 路由（核心、映射、工作区下载） | 路由处理函数的开头；未带判定结果到达 `dispatch_http_request` 的调用在那里再判定一次 | 同一请求只判定一次；流式接口在开始输出之前返回状态码 |
| `/file-api/raw-file`、`/file-api/upload-obs`、`/file-api/download` | 这组路由共用的路由级依赖 `require_user_plane` | 通过后按认证出的用户处理 |
| `/api/trajectory/*` | 轨迹路由的 HTTP 中间件 | 通过后按认证出的用户读取 |
| `/ws`、`/ws/git` 握手 | 握手被接受之前 | 通过后认证出的身份作为连接身份 |
| `/ws` 连接上的每条上行消息 | `_handle_raw_message` 的开头 | 见 3.5 |
| `POST /api/ag-ui/run` | AG-UI 的线程占用之前 | 每轮含工具回填均检查平台会话、组织、实例和 Agent 执行权限，预检 OPTIONS 不做业务认证 |

以下入口不经过判定，包括 `/api/v1/health`、`/api/v1/connection/status`（就绪探针，可以不带会话凭据）、静态资源、账号登录与 MCP OAuth 路由、MCP 应用沙箱页，以及 Manager Server 调用的管理面路由（它们有自己的鉴权）。`connection.status` 方法列入 `user_plane_gates_method` 的例外，路由层和分发层都按它跳过。

### 3.2 判定顺序

依次执行，任何一步不通过即停止：

1. 取凭据。没有凭据：401 `UNAUTHORIZED`。
2. 用凭据调用身份中心 `GET /v1/auth/user-session`。401 或 403：按同样的状态码拒绝。其他故障：按 503 处理。
3. 收集三个身份字段的声明值（请求头、query，以及入口读取到的 JSON 正文）。同一个字段出现不同的值：403 `AMBIGUOUS_USER_ID`。
4. 核对声明值。声明的用户不是认证出的用户：403 `USER_MISMATCH`。声明的组织不在用户的组织列表里：403 `GROUP_NOT_MEMBER`。
5. 判断入口是否必须带 `bot_id`。HTTP 路径等于 `api/v1/sessions`，或以 `api/v1/chat/`、`api/v1/sessions/` 开头；WS 握手的路径不是 `/ws/git`。必须带而没有带：403 `AGENT_SCOPE_REQUIRED`。
6. 实例准入：读取授权给该用户或其所属组织所在实例的行（占位组织 `__none__` 不算组织，不参与查询），只看启用且未过期的；`login_policy=deny` 的行进入拒绝集合，其余进入允许集合；允许集合非空且拒绝集合为空才通过。不通过：403 `INSTANCE_NOT_ADMITTED`。读取失败或超时：503。

### 3.3 HTTP 结果

AG-UI 保留 `{"error", "code"}` 响应结构。公共门禁核对请求头、query 和 2 MiB 上限内的 JSON 顶层声明。实例准入通过后，AG-UI 单独要求 `group_id` 和 `bot_id`，缺失时返回 403 `AGENT_SCOPE_REQUIRED`。随后按 `chat.send` 检查 Agent 执行权限，拒绝返回 403，授权依赖不可用返回 503。详见 [AG-UI HTTP 入口规约](../ag_ui/S_01_http_ingress.md)。

| 结论 | 状态码 | `/api/v1` 响应体 | 另外两组入口的响应体 |
| --- | --- | --- | --- |
| 拒绝 | 401 或 403 | `{"request_id", "ok": false, "error": {"code", "message", "details"}, "metadata"}` | `/file-api`：`{"ok": false, "error", "code"}`；`/api/trajectory`：`{"error", "code"}` |
| 依赖不可用 | 503 | 同上，`code` 为 `SERVICE_UNAVAILABLE` | 同上 |

### 3.4 WS 握手结果

拒绝或依赖不可用时握手不被接受，Gateway 返回 HTTP 响应：没有凭据或会话无效 401；其他拒绝 403；依赖不可用 503。响应体为 `{"detail": "<说明>"}`。

握手已经由渠道注册的握手认证（`set_handshake_auth`）或扩展绑定了身份时，不再做本规约的判定，沿用原有路径。

### 3.5 上行消息复核

连接带有握手时认证出的身份时，每条上行消息转发之前复核：

1. 用握手时的凭据重新调用身份中心。会话无效，或返回的用户与握手时的用户不同：不通过。
2. 握手时的 `group_id` 必须仍在用户的组织列表里。握手时没有声明组织则不核对。
3. 用重新校验得到的用户和组织列表确认实例准入（规则同 3.2 第 6 步）。

`bot_id` 不复核。复核不通过：这条消息不转发，连接以 1008 关闭，原因取错误码。身份中心或 Manager 库不可用：连接以 1011 关闭。同一连接上同时到达的多条消息共用一次进行中的复核；复核结果不在时间上缓存。下行消息不受影响。

### 3.6 通过判定后的身份

- 用户取身份中心返回的 `user_id`；作用域里的 `group_id`、`bot_id` 取客户端声明并已核对的值。
- 作用域不含 `gateway_id`：请求头 `X-Gateway-Id` 里的值没有可供核对的依据，下游（AgentServer 的透传、Gateway 的事件分组）也不按它做路由或鉴权。
- 认证得出的组织列表（见第 2 章不变量第 2 条）写入请求元数据的 `user_groups` 键，供 Agent 准入使用（见 3.7）。
- 需要在一次请求里再次使用身份的入口（例如 `/api/v1/cron/runs/live` 的订阅范围）取 `request.state.user_plane_identity`，不重新读取请求头。

### 3.7 Agent 准入的组织归属

用户面的入口把认证得出的组织列表放在请求元数据的 `user_groups` 键里，随消息进入信封的 `channel_context`。这个值由 Gateway 按认证结果写入，客户端在消息里给出的同名键不生效。Agent 准入读到这个列表时，路由里的 `group_id` 必须是其中之一，否则拒绝（`FORBIDDEN`），对准入范围内的所有方法一致；无组织用户的列表只有占位组织 `__none__`。没有这个列表的请求不做这项核对。

## 4. 配置

| 环境变量 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- |
| `GATEWAY_IDENTITY_CENTER_URL` | 是 | 无 | 身份中心地址 |
| `GATEWAY_IDENTITY_CENTER_TIMEOUT` | 否 | 15 | 单位秒。等待身份中心应答的超时，约束读、写和连接池阶段，不是一次调用的总耗时上限 |
| `GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT` | 否 | 5 | 单位秒。建立连接的超时，不得大于 `GATEWAY_IDENTITY_CENTER_TIMEOUT`，否则启动报错；一次调用的最坏耗时是两项之和 |
| `GATEWAY_MANAGER_DB_TYPE` | 是 | 无 | `postgresql`、`mysql`、`sqlite` |
| `GATEWAY_MANAGER_DB_HOST`、`_PORT`、`_USER`、`_PASSWORD`、`_NAME` | 网络库必填 | 无 | Manager 库的只读连接 |
| `GATEWAY_MANAGER_DB_SQLITE_PATH` | `sqlite` 必填 | 无 | 数据库文件路径 |
| `GATEWAY_MANAGER_PG_SCHEMA` | 否 | `public` | PostgreSQL 下视图所在的 schema |
| `GATEWAY_MANAGER_DB_QUERY_TIMEOUT` | 否 | 5 | 单位秒 |

账号只需要视图 `user_access_instance_grant` 的读取权限。Gateway 用自己库里的 `cluster_identity` 确定所属实例；还没有读到实例标识时，实例准入按依赖不可用处理。

## 5. 适用限制与兼容性

- 调用身份中心和读取 Manager 库都是每个请求一次、每条上行消息一次，不缓存。身份中心和 Manager 库的时延直接计入请求时延。身份中心的连接池随门禁实例复用，Gateway 停止时随门禁一起关闭。
- `close_user_plane_gate()` 先取下当前实例，没有实例时直接返回。旧实例依次尝试关闭身份中心连接池和 Manager 库连接，前一步报错或取消不跳过后一步。等待期间重复取消不打断收尾，也不清除新实例。两步结束后优先传播调用方的首次取消，其次是依赖取消，最后是首个普通错误。门禁不另设关闭超时，也不重试依赖内部失败。
- 启用后，直接访问 Gateway 且只带 `X-User-Id` 这类身份头的请求会被拒绝（401），因为它们没有平台会话。
- 企业版 `off` 部署模式下本规约不生效，Gateway 沿用原有的认证方式。这类环境不能部署停止校验的 user-backend。
- 启用后配置不完整或两项超时取值矛盾时启动失败，错误信息列出有问题的变量。
- user-backend 尚未停止它自己的校验。两侧同时校验时结果一致，客户端看到的行为不变。

## 6. 关联规约与验证索引

- 设计与决策依据：[D-20261205-1646-enterprise-user-plane-auth](../../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md)。
- 实施记录与验证证据：[F_20261205_1754_enterprise_user_plane_auth](../../features/F_20261205_1754_enterprise_user_plane_auth.md)。
- 门禁停机：[连接回收设计](../../designs/active/D-20261230-1048-user-plane-gate-close/design.md)、[关闭故障与回归](../../bugfix/enterprise/user_plane_auth/B_20261230_1051_user-plane-gate-close.md)，检查入口 `test_user_plane_gate.py::TestClosing`。
- 契约检查：`tests/unit_tests/enterprise/user_plane_auth/`（判定规则）、`tests/unit_tests/gateway/test_web_http_user_plane.py` 与 `test_enterprise_user_plane_entries.py`（HTTP 入口）、`tests/unit_tests/channel/test_web_handshake_user_plane.py`（握手、连接身份、上行复核）、`tests/unit_tests/extensions/test_runtime_tenant_and_admission.py`（Agent 准入）。
