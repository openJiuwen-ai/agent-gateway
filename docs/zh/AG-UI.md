# AG-UI 接入指南

## 1. Gateway 的职责

应用通过 Gateway 的 `POST /api/ag-ui/run` 发送消息，以 SSE 接收文本和工具调用。Gateway 将 AG-UI 请求转换成 [E2A](reference/e2a-protocol.md)，交给 AgentServer 执行。入口与 WebChannel 共用 HTTP 服务，无需另开端口。

Gateway 负责认证、会话绑定、输入校验与事件转换；AgentServer 负责模型和后端工具执行，应用负责执行自己声明的工具。

Gateway 按调用身份和 `threadId` 关联宿主会话，`runId` 标识一次运行。同一会话的后续请求继续使用原 `threadId`，每轮使用新的 `runId`。

同一线程不能并发运行。Gateway 保存会话绑定、消息引用、待返回工具批次和运行记录。收到 `RUN_FINISHED` 时，当前轮次的状态已提交，线程已释放。应用可以立即用新 `runId` 发起下一轮。

## 2. 连接入口

需要部署包含 AG-UI 路由的 agent-gateway，以及支持客户端工具和 `execution.status` 的 JiuwenSwarm。

新建 AG-UI 会话的模型由 AgentServer 配置决定。

AG-UI 随 WebChannel 默认启用。按[快速开始](tutorial/01-quick-start.md)配置下游连接后启动 Gateway：

```bash
uv run agent-gateway --port 19000
```

默认允许任意 Origin，响应返回 `Access-Control-Allow-Origin: *`。设置 `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` 后，AG-UI 的预检和运行请求都按 WebSocket 的规则校验 Origin。通过 `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS` 配置允许的 hostname，以逗号分隔。列表中的 `none` 放行不带 Origin 头的请求。`Origin: null` 会被拒绝。通过校验的跨域响应返回请求的 Origin，被拒绝的请求返回 HTTP 403 和 `ORIGIN_NOT_ALLOWED`。

个人版和企业非 runtime 模式沿用 WebChannel 的握手认证。未配置握手认证时使用匿名身份。企业 runtime 模式每轮均要求平台身份，不能通过应用状态覆盖。

### 企业版用户面认证

同时配置 `JIUWENSWARM_EDITION=enterprise` 和 `GATEWAY_AGENT_CLIENT_MODE=runtime` 时，首次对话、工具回填和后续消息都要提供当前平台凭据、组织和目标 Agent。沿用 WebChannel 的身份中心、Manager 实例授权和 Agent 资源配置。向 Gateway 发送的请求头示例如下。

```http
POST /api/ag-ui/run HTTP/1.1
Authorization: Bearer <platform-access-token>
X-Group-Id: finance
X-Bot-Id: expense-agent
Content-Type: application/json
Accept: text/event-stream
```

请求体使用第 3 节的 AG-UI 格式。优先使用 `Authorization`，未提供时支持平台 Cookie `openjiuwen_user_access_token`。仅使用 Cookie 认证时必须发送 `Content-Type: application/json`，否则返回 HTTP 415。建议经同源代理访问。跨域调用推荐使用 Bearer，企业用户面预检额外允许 `X-Group-Id`、`X-Bot-Id` 和可选的 `X-User-Id`，不开放跨域 Cookie 凭据响应。

用户以平台会话为准。请求头、query 和 JSON 顶层的 `user_id`、`group_id`、`bot_id` 声明需要一致。无组织用户显式使用平台约定的 `__none__` 组织。已配置的握手认证仍可拒绝请求，绑定的用户也必须与平台会话一致。

企业用户面先用原始请求体核对上述三个字段。通过认证和授权后，Gateway 在校验 `RunAgentInput` 前移除这三个顶层字段和不参与路由的 `gateway_id`。路由使用已核验的身份。`state`、`forwardedProps` 中的同名字段保留为应用数据，不能覆盖路由身份。

每轮先检查用户所属组织、实例访问权限和 Agent 执行权限，再占用线程。无有效会话返回 401，身份冲突、缺少作用域或无权限返回 403，认证或授权依赖不可用返回 503。入口拒绝不登记运行、不触发业务扩展、不改变原审批。下游在实际执行前仍会按具体操作核验权限。

### 生产部署建议

Origin 校验关闭且未配置认证时，任何能访问 Gateway 的网页都可以跨站以匿名身份调用 Agent 并读取 SSE 响应，即使 Gateway 只监听本机地址。生产环境应配置认证，并可通过上述开关或前置反向代理限制浏览器来源。对公网或不受信任的网络开放时，应要求调用方提供有效凭据。浏览器应用可通过 `Authorization` 请求头传递令牌。

### 跨副本续跑与存储切换

WebChannel 启动时根据版本、部署形态和 Gateway 数据库配置自动选择 AG-UI 线程存储，无需单独配置。

| 部署形态 | 线程存储 |
| --- | --- |
| 个人版 | 继续使用工作区的 `agent/.checkpoint/ag_ui.sqlite3` |
| 企业单机 | Gateway 使用 SQLite 时沿用原文件，使用 MariaDB 或 PostgreSQL 时复用该数据库 |
| 企业分布式、主备或多副本 | 所有副本复用 Gateway 的共享数据库。配置为 SQLite 时 WebChannel 拒绝启动 |

企业版在以下任一条件成立时要求共享数据库：配置文件 `gateway.deployment_mode` 或环境变量 `DEPLOYMENT_MODE` 声明 `distributed`、`active-standby`，或 `GATEWAY_REPLICAS` 大于 1。分布式或主备部署缩容到单个 Pod、Redis 降级时仍须使用共享库。

用 `uv sync --extra enterprise` 安装企业版依赖。所有副本须指向同一个逻辑 Gateway 的同一可写主库和 schema。沿用 Gateway DB 配置，MariaDB 使用 `GATEWAY_DB_TYPE=mysql`，PostgreSQL 使用 `GATEWAY_DB_TYPE=postgresql`。启动时检查实际方言及 `ag_ui_threads`、`ag_ui_runs` 两张表的可读性、列和主键。共享库不可用时禁止回退到本地文件。

首次切换前暂停新请求，排空执行，备份各实例的 SQLite 文件。此版本不会导入旧文件。若仍有会话或待审批工具需要保留，应先完成数据迁移和逐项核对，再切换流量。避免旧版 SQLite 和共享库实例同时处理同一批线程。新库产生写入后，回退镜像也必须兼容该库。

企业 runtime 按组织、Agent、用户和 `threadId` 隔离线程与运行记录。允许刷新令牌，回填时仍须使用原身份作用域。切换组织、Agent 或用户将访问独立线程，不能代替原用户回填。不会回读仅按用户或匿名身份保存的旧线程。其他模式沿用原身份键。运行中的 SSE 连接无法迁移。

### 失败与重试

- 同一线程按顺序检查执行占用、历史完整性、运行重复，分别返回 HTTP 409 和 `THREAD_BUSY`、`HISTORY_INCOMPLETE`、`DUPLICATE_RUN`。抢占失败不会登记新运行。抢占成功后即使历史或工具校验未通过，修正请求也须更换 `runId`。
- 开流后，若 Runtime 首次选路失败，Gateway 确认未向宿主派发后先释放线程，再发送 `RUN_ERROR` 和 `SERVICE_UNAVAILABLE`。可用新的 `runId` 回填原工具结果，无需重新执行工具。已经尝试派发后的重新选路失败不能作为未执行的证据。
- 存储故障在开流前返回 HTTP 503 和 `STORE_UNAVAILABLE`，开流后尽可能发送 `RUN_ERROR`。如果登记已提交但响应超时，Gateway 仅在回查确认仍由本次请求占用且快照未变时释放，并保留已登记的 `runId`。未收到终帧时先核对原运行和工具执行结果，避免重复产生外部操作。
- 如果共享库已提交线程占用，但提交回执丢失且回查也失败，本次请求返回 `503 STORE_UNAVAILABLE`，不会向宿主派发。占用仍保存在数据库中，换用新 `runId` 重试同一线程可能返回 `409 THREAD_BUSY`。重启 Gateway 不会清除占用。
- 原执行结果不明时保留占用。运维人员可用库中的 `owner_pod`、`claimed_at` 和 `active_request_id` 核对宿主执行记录。`claimed_at` 仅记录占用时间，不能据此判定执行已停止，Gateway 不按超时自动解锁。等待应用回填工具的线程在提交成功后已释放占用。

## 3. 发起对话

请求使用 `Content-Type: application/json` 和 `Accept: text/event-stream`。下面是首轮请求体：

```json
{
  "threadId": "counter-thread",
  "runId": "run-1",
  "messages": [{"id": "user-1", "role": "user", "content": "将计数器设为 3"}],
  "tools": [{
    "name": "set_counter",
    "description": "设置计数器",
    "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}, "required": ["value"]}
  }],
  "state": {"counter": 0},
  "context": []
}
```

后续请求保留已同步消息的 ID、角色和顺序，再追加一条文本用户消息，或一整批工具结果；这两类新增输入不能混在同一轮。应用需保存流中生成的 assistant 消息和工具调用，不能只发送最新一句话。

Gateway 校验历史后，仅将新增输入转换为 E2A `chat.send`，不会重复发送整段对话。

`state` 和 `context` 是本轮临时应用数据，在执行及工具恢复时提供给模型，不写入持久对话。`forwardedProps` 映射为宿主 metadata，不自动注入模型，也不能改变身份、渠道或权限。仅更新状态不能启动一轮运行。

## 4. 应用工具闭环

`tools` 声明本轮可用的应用工具。宿主保留已有后端工具；应用工具不能与其重名，也不会复制到子 Agent。每轮重新声明工具，省略或传空数组会移除本接入此前注册的工具。

工具执行按以下步骤完成：

1. 接收 `TOOL_CALL_START / ARGS / END`，保存工具调用 ID、名称和完整参数。
2. 在应用侧执行该批工具，更新应用状态。
3. 使用新的 `runId`，在消息历史后追加全部 `role=tool` 结果，以 `toolCallId` 对应调用 ID，并携带最新 `state`。
4. Gateway 根据保存的工具调用 ID 与宿主中断对应关系，将结果转换为宿主原生中断恢复输入，模型继续回答。

必须一次返回整个等待批次。缺失、重复或未知结果会被拒绝；不能在等待工具时直接追加用户消息。工具结果目前只支持文本。即使下一轮不再声明某工具，已发出的调用仍可返回结果。

## 5. 结束、错误与恢复

流包含 `RUN_STARTED`、文本消息事件、应用工具事件，以及 `RUN_FINISHED` 或 `RUN_ERROR`。等待应用工具也会结束当前运行，应用完成工具后需发起下一轮；它不等于整个对话已经完成。

Gateway 根据宿主 `execution.status` 判断执行成功或进入工具等待，不能仅凭文本结束或连接关闭判断成功。请求校验错误在开始流之前以 HTTP 错误返回，流内失败通过 `RUN_ERROR` 表达。

断线或超时会触发 Gateway 对当前宿主执行的定向取消。取消未确认时，线程仍保持占用，避免重复执行。已经持久化的工具等待点可用于后续恢复，但不支持断线续传 SSE 或自动重放在途执行。重开线程时 Gateway 会核对宿主历史，历史不匹配需处理后再继续。

## 6. 当前边界

当前实现支持 AG-UI 1.0 的文本对话与应用工具闭环，根会话使用普通 Work 模式。后端工具、MCP、技能及同步子 Agent 按宿主配置可用。

不开放 Code、Team、Plan、Goal、后台派发和宿主交互审批界面，也不支持 AG-UI `resume` 输入。需要询问用户时使用普通文本；工具执行若需要新的人工授权，会返回拒绝结果，已有权限规则仍生效。

本文依据两侧当前源码整理，不代表已完成真实模型、浏览器应用与 Gateway 的端到端联调。
