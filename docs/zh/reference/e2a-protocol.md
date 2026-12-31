# E2A（Everything-to-Agent）协议说明

> **实现**：`e2a`（`models.py`、`adapters.py`、`constants.py`、`__init__.py`）。**版本**：`E2A_PROTOCOL_VERSION`（默认 `1.0`）。**冲突时**：以 `models.py` 中 dataclass 字段为最终实现源，并回头修正本文。请求：`E2AEnvelope`；响应：`E2AResponse`。
> **English**：[../../en/reference/e2a-protocol.md](../../en/reference/e2a-protocol.md)

---

## 0. 文档位置与单一真源

| 位置 | 角色 |
|------|------|
| **docs/zh/reference/e2a-protocol.md**（本文，中文） | 规范说明、易混点、示例 |
| **docs/en/reference/e2a-protocol.md** | 同上，英文版 |
| `e2a/models.py` | 请求 `E2AEnvelope`、响应 `E2AResponse` 与子结构；`from_dict` / `to_dict` |
| `e2a/constants.py` | **`E2A_SOURCE_PROTOCOL_*`**、**`E2A_RESPONSE_KINDS`**、**`E2A_RESPONSE_STATUS_*`**、ACP 方法名与 SessionUpdate 字符串（运行时以元组为准） |
| `e2a/adapters.py` | ACP / A2A → E2A；E2A → ACP JSON-RPC；**`E2AResponse` → ACP / A2A 投影**（见 §8） |
| `e2a/__init__.py` | 对外导出 |

---

## 1. 定位与边界

- **经 Gateway 规范化之后**发往 AgentServer 的载荷，用 E2A 表达；通道原始字段在 **Gateway 入口映射**到规范化字段（`user_id`、`message_id`、`params` 等），**不要求**把整包 channel JSON 当作 E2A 主路径。
- **`channel_context`**：可选；仅过渡或无法落入规范化字段的残余键；`from_dict` 可将旧 `metadata` 迁入以兼容历史。
- E2A **不规定**传输层（WebSocket、HTTP 等）。

`config.moa_status` 始终经 E2A 在目标 AgentServer 执行，包括单用户 WebSocket
部署和 AgentOS 路由。Gateway 转发 `params.model_selection` 和已认证用户身份，
不读取本地 MoA 配置。成功响应包含 `configured`，配置就绪时还包含
`aggregator_model_name` 和 `aggregator_alias`，不包含凭据。AgentServer 客户端
缺失或尚未就绪时，Gateway 返回 `SERVICE_UNAVAILABLE`，不在自身目录中回退执行配置检查。

### WebSocket 断线恢复

Gateway 的 WebSocket 客户端在异常断线后保留目标 URI 与鉴权头。
`server_ready=false` 表示当前传输未就绪，不代表后续请求不能尝试重连：
统一 unary 代理（包括 `fetch_agent_unary`）允许完成过连接建立的客户端在发送前按需重连。
首次建连及其失败后的启动重试由启动流程负责，代理不并发发起第二次连接。
并发请求等待同一次重连握手；重连失败或请求超时后返回既有错误，下一次请求仍可重试。
握手被请求超时取消时关闭未完成的连接。显式 `disconnect()` 清除重连配置。
此时仍在重连或等待重连的请求不会在迟到的连接或后续新连接上发送，旧握手也不会恢复已清除的配置。
已经发出的业务请求不会自动重放，避免重复创建会话等副作用。
同一条连接的收发故障只触发一次断连通知。旧连接迟到的错误不会中断重连后的请求。
这属于 Gateway 传输行为，不改变 E2A 线协议或 Agent Runtime 的就绪语义。

个人版固定目标部署注入恢复适配器后，Gateway 消费 `runtime.state` 的
`payload.instance_state=terminal_failed` 并在后台请求恢复。恢复期间 Gateway 仍向
Web 发出独立的 `connection.ack`。`connection.status` 保留 `agent_ready`，并返回
`agentserver_connected`、`runtime_ready`、`runtime_state`、`instance_state` 和
`recovery_state`。`recovery_state` 为 `restarting`、`recovery_failed`、`ready`
或 `null`（无已确认的就绪或恢复状态）。Gateway 不缓存或补发恢复期间的聊天请求。
仅断链、未收到终态的场景仍走现有连接逻辑，不触发进程重启。

端到端恢复还需要 Swarm 侧配套：启动器须注入恢复回调，AgentServer Front 须在
`connection.ack` 中提供 `payload.agentserver_instance_id`，并通过 `runtime.state`
上报 `payload.instance_state=terminal_failed`。替代实例须在原地址通过 ACK 的
`payload.readiness` 或状态事件的 `payload.runtime_state` 报告执行就绪，并提供新的
实例 ID。仅 WebSocket 连通不算恢复就绪。本次仅交付 Gateway 消费侧，未包含 Swarm
生产侧接入或端到端验证。恢复失败后 Gateway 退避重连，不重复调用进程恢复。

---

## 1.1 TUI 会话接口约定

TUI 的 `session.list` 成功响应包含以下字段：

| 字段 | 含义 |
|------|------|
| `sessions` | 经本地有效性、通道、项目和当前会话过滤，再排序并按 `limit` 截取的会话列表 |
| `total` | AgentServer 返回的源结果总数；上游未提供时为 `null` |
| `page_count` | 本次上游 `sessions` 数组的原始行数，在本地过滤及截取之前计算，包含随后被丢弃的无效行；**不是分页页数** |
| `current_branch` | 当前项目的 Git 分支；无法解析时为 `HEAD` |

调用方可用 `page_count` 与请求页大小比较，判断源页是否已满，不能用过滤后的
`sessions` 长度判断。AgentServer 客户端尚不存在时，返回
`{"sessions": [], "total": 0, "page_count": 0, "current_branch": "HEAD"}`。

`session.archive`、`session.unarchive` 与 `session.delete` 只从 `params` 读取目标：
`session_ids`（1 到 100 个 ID）或一个非空白的 `session_id`。`session_ids` 优先：
与它同时出现的 `session_id` 只是请求上下文（TUI 客户端会在每个请求中附带当前会话），
不做校验、不作为目标、也不会转发。未提供 `session_ids` 时，归档与恢复会把单个
`session_id` 转换为 `session_ids: [session_id]` 后转发。
目标非法时返回 `BAD_REQUEST`：`session_ids must contain 1 to 100 IDs`、
`invalid resource ID`、`invalid session_id`，或缺少目标时的
`session_ids is required`（归档/恢复）/ `session_id is required`（删除）。

TUI 连接从握手请求头（`X-Group-Id`、`X-Bot-Id`、`X-Gateway-Id`，优先）或 URL 查询参数
取得 `group_id`、`bot_id`、`gateway_id`，用户身份取自认证后的连接。
转发请求、生命周期轮询与事件投递均使用该路由范围。

每个转发的 TUI 请求都会分配唯一的上游 ID。响应和流事件发回原连接并恢复客户端 ID，
请求引用仅在同一连接内解析。仅前台请求（`session.create`、`session.switch`、
`history.get`、`chat.send`、`chat.resume`）会改变窗口绑定的会话。

重连是唯一的例外。TUI 连接在未显式退出的情况下断开时，Gateway 将其绑定的会话和在途请求
关联保留 55 秒。同一用户、同一路由范围的下一个连接可以通过前台请求取回；在该连接尚未绑定
任何会话时，携带该 `session_id` 的其他请求也可以取回。`session.*` 请求不会触发重新绑定，
因为它们的 `session_id` 可能指向其他会话。被中断轮次的流事件随后在新连接上继续下发，
并恢复客户端自己的请求 ID；断开连接上所发请求的响应（`res`）不再投递。
`session.switch` 仅在 AgentServer 接受后绑定；未通过原连接或目标会话校验的响应
以 `ok: false`、错误码 `INTERNAL_ERROR` 结束本次切换。若在 Gateway 的 unary 超时
加一小段余量内始终没有响应到达，本次切换以 `ok: false`、错误码 `AGENT_SERVER_TIMEOUT`
结束，目标会话随即释放，之后到达的响应被丢弃。

项目生命周期事件只发送给绑定会话属于该项目的窗口，项目归属通过 AgentServer 元数据解析。
会话删除后保留最后已知的项目归属；归属未知时在下次轮询重试。项目修订号没有变化时，
已解析的归属最多复用 30 秒，因此会话移动到其他项目最迟在该间隔内被识别。会话事件发送给绑定该会话的
窗口（请求自身的结果也发给请求方）。窗口的首轮快照按修订号各回放一次项目事件、其完成事件及阻塞执行的会话状态；
重连会再次回放，客户端需幂等处理这些事件。

---

## 2. 易混点：`method` 的两种含义（必读）

同一字段 **`method`** 在不同来源下含义不同，**不是**两套字段，也**不要**与 `request_id` / `message_id` 混用。

| 来源 | `method` 典型取值 | 说明 |
|------|-------------------|------|
| **网关 → AgentServer** | `chat.send`、`history.get`、`chat.interrupt`、… | 项目内 RPC 名；**不在** `constants.ACP_CLIENT_TO_AGENT_METHODS` 中枚举 |
| **ACP 经 `envelope_from_acp_jsonrpc` 转入** | `session/prompt`、`initialize`、… | 与 JSON-RPC `method` 一致；完整列表以 **`constants.ACP_CLIENT_TO_AGENT_METHODS`** 为准 |
| **内部特殊** | `null` | 例如心跳等无 RPC 枚举的场景 |

**出口转 ACP**：`envelope_to_acp_jsonrpc_call` 仅在 `method == "session/prompt"` 时经 `merge_params_to_acp_prompt` 从 **`params`** 补全 `prompt`；若当前 `method` 为 `chat.send`，需**另行**在业务适配层映射为 ACP 的 `session/prompt` 与 `params`，否则生成的 JSON-RPC 对纯 ACP 端无效。

---

## 3. 与 ACP、A2A 的关系（摘要）

| 维度 | ACP | A2A | E2A（对内） |
|------|-----|-----|-------------|
| 角色 | JSON-RPC 会话 | Task / Message / Card | 统一信封；外部经适配器**转入** |
| `method` | JSON-RPC method | 抽象操作（绑定层映射） | 见 **§2** |
| 扩展 | `_meta` | `metadata` | 网关用规范化字段；`a2a_metadata` / `acp_meta` 仅互操作 |

ACP 按 `sessionId` 管理在途提示。同一连接上的不同会话可以并行。新提示只替换同一会话的旧提示，`session/cancel` 只中断指定会话。

`session/cancel` 仅作用于当前连接拥有的在途提示；其他连接发起的取消不执行，JSON-RPC 请求仍返回 `result: null`。提示的 `stopReason: cancelled` 确认网关已结束该提示；随后对 AgentServer 的中断是尽力而为，不保证后端工作已停止。

---

## 4. `E2AEnvelope` 字段表

### 4.1 基础与关联

| 字段 | 类型 | 说明 |
|------|------|------|
| `protocol_version` | string | 默认 `1.0` |
| `request_id` | string / null | 网关↔AgentServer 主 id（流式 chunk 对齐） |
| `jsonrpc_id` | string / number / null | ACP 转入时的 JSON-RPC `id` |
| `correlation_id` | string / null | 追踪链，与 `request_id` 分工不同 |
| `task_id` / `context_id` | string / null | A2A 对齐 |
| `session_id` | string / null | 会话 |
| `message_id` | string / null | 平台或 A2A 消息 id；语义勿与 `request_id` 混 |
| `is_stream` | boolean | 是否流式响应 |
| `traceparent` | string / null | 顶层 W3C 追踪上下文，供 AgentServer 关联上游调用 |

#### Gateway 到 AgentServer 的投递追踪

一体机通过 WebSocket 投递已采样的用户请求时，每次调用产生一个 `gw.e2a.request` CLIENT Span。
发送信封的 `traceparent` 指向该 Span。典型父子关系为
`gw.session.message` → `gw.e2a.request` → AgentServer 执行 Span。
频道配置同步等派生请求复用已有的 `gw.agent.request`。两类调用均可按 `rpc.system=e2a` 和 `rpc.method` 查询。

单次响应调用的 `response_wait_timeout_ms` 表示 E2A 客户端等待响应的时限。若调用方的期限先到，
客户端的等待会被取消，Span 可能显示 `cancelled`。失败或超时时，`error.type` 记录异常类名或
`chat.error`、`runtime.error`、`agent_response` 等响应分类，不记录错误正文。

投递计时包含等待发送锁、写入和等待响应。单次请求在解析响应后结束，流式请求记录首帧事件
`response.first`，在首个 `is_complete=true` 的完成帧结束。迟到帧的等待时间不计入投递耗时。
入口 Span 继续记录客户端写回。未采样的请求保留未采样标记。没有关联的 Gateway 请求时，
传输层保留信封原有的追踪字段，不主动创建根 Span。

### 4.2 `provenance`（`E2AProvenance`）

| 字段 | 说明 |
|------|------|
| `source_protocol` | `e2a` / `acp` / `a2a`（常量见 `E2A_SOURCE_PROTOCOL_*`） |
| `converter` / `converted_at` / `details` | 转换组件、时间、线索（如 `jsonrpc_method`） |

手工构造且未改默认时 `source_protocol` 为 `e2a`。旧字段 `binding` 会迁入 `provenance.details.migrated_from_binding`（兼容）。

### 4.3 时间、身份、入口

| 字段 | 说明 |
|------|------|
| `timestamp` | **规范**：RFC 3339 UTC 字符串；`from_dict` 可接受 float/int 纪元秒并规范化 |
| `identity_origin` | `system` / `user` / `agent` / `service` |
| `channel` | 入口名；**只写 `channel`**。`from_dict` 可读 `channel_id` |
| `user_id` / `source_agent_id` | 用户或上游 Agent |

`timestamp`（业务时刻）≠ `provenance.converted_at`（转入 E2A 时刻）。

### 4.4 `method`、`params`、桥接

| 字段 | 说明 |
|------|------|
| `method` | 见 **§2**；`from_dict` 可读 `req_method` |
| **`params`** | **唯一业务参数字典**（与 JSON-RPC `params` 对齐）：RPC 选项、用户正文、多模态块、附件等**全部**放在此对象内，**不再**使用顶层 `payload`（见下表约定） |
| `ext_method` | `method == "ext"` 时的真实名 |
| `session_update_kind` | 桥接 ACP `session/update` 时，与 `constants.ACP_SESSION_UPDATE_KINDS` 一致 |
| `expected_output_modes` | A2A `acceptedOutputModes` |

**`params` 常用键约定**（可按业务扩展，以下为与 ACP 桥接协作的推荐名）：

| 键 | 用途 |
|----|------|
| `prompt` | 已是 ACP ContentBlock 数组时直接使用（`merge_params_to_acp_prompt` 不覆盖） |
| `content_blocks` | 与 ACP `Vec<ContentBlock>` 同构的 JSON 数组；在 `method==session/prompt` 且无 `prompt` 时可映射为 `prompt` |
| `text` / `content` / `query` | 纯文本用户输入；无 `prompt`/`content_blocks` 时取第一个非空字符串生成单条 `text` block |
| `files` / `attachments` | 附件列表，元素形状见 **`E2AFileRef`**（`uri` 必填） |
| `mode` | 运行模式，取值与语义见 [模式系统](https://gitcode.com/openJiuwen/jiuwenswarm/blob/develop/docs/zh/模式系统.md) |
| `work_mode` | 可选。Web 组合字段，取值 `work` / `code`；与 `mode` 一起决定 work/code profile，以及是否开启硬规划模式。详见 [模式系统](https://gitcode.com/openJiuwen/jiuwenswarm/blob/develop/docs/zh/模式系统.md) 中「工作模式（work_mode）」 |
| 其他 | 如 `page_idx`、心跳文案等，随网关 RPC 自由扩展 |

### 4.5 `auth`、扩展槽

| 字段 | 说明 |
|------|------|
| `auth` | `E2AAuth`：凭据引用等 |
| `channel_context` | 可选溢出 / 旧 `metadata` 兼容，见 **§1** |
| `a2a_metadata` | **仅** A2A 互操作（与适配器参数名 `metadata` 对应） |
| `acp_meta` | 在 `merge_params_to_acp_prompt` 中合并入 `params._meta`（见 §7） |

---

## 5. 子结构（摘要）

- **`E2AFileRef`**：附件元素推荐形状（`uri` 必填；`name`、`mime_type`、`size`、`_meta` 可选）；通常出现在 **`params.files`** 或 **`params.attachments`** 数组中。
- **`E2AAuth`**：`method_id`、`bearer_token`、`api_key_ref`、`credential_ref`、`extra_headers`、`_meta`

---

## 6. `constants.py` 中的 ACP 字符串（桥接参考）

以下**仅**用于 ACP 桥接或文档对照，**运行时**以 `e2a.constants` 中元组为准：

- **`ACP_CLIENT_TO_AGENT_METHODS`**：客户端 → Agent 的 JSON-RPC method 名
- **`ACP_AGENT_TO_CLIENT_METHODS`**、**`ACP_NOTIFICATION_NAMES`**：下行 / 通知
- **`ACP_SESSION_UPDATE_KINDS`**：`session_update_kind` 取值
- **`E2A_RESPONSE_KINDS`**、**`E2A_RESPONSE_STATUS_*`**、**`E2A_A2A_STREAM_BRANCHES`**：响应 `response_kind` / `status` / `a2a.stream_event.branch`（见 **§12**）

**网关 RPC**（`chat.send` 等）由项目自行约定，**不**放在上述元组中。

---

## 7. `merge_params_to_acp_prompt`

Python：`e2a.merge_params_to_acp_prompt(envelope)`。

当且仅当 **`method == "session/prompt"`** 时：

1. 若 `params` 已有 `prompt`，不覆盖。
2. 否则若 `params.content_blocks` 为非空数组，用作 `prompt`。
3. 否则若 `params.text`、`params.content`、`params.query` 中有非空字符串，生成单条 `{ "type": "text", "text": "..." }` 作为 `prompt`。
4. 若信封有 `session_id` 且 `params` 无 `session_id`，则写入。
5. 将 `envelope.acp_meta` 合并进 `params._meta`。

其他 `method` 直接返回 `params` 的浅拷贝。

---

## 8. 适配器（`adapters.py`）

| 函数 | 作用 |
|------|------|
| `envelope_from_acp_jsonrpc` | ACP JSON-RPC → E2A，`provenance.source_protocol=acp`，`method` 为 ACP method |
| `envelope_from_a2a_send_message` | A2A SendMessage 语义 → E2A；参数 **`metadata`** 写入 **`a2a_metadata`**（A2A 专用，不是网关 `metadata`） |
| `envelope_to_acp_jsonrpc_call` | E2A → JSON-RPC 描述；不修改 `provenance` |
| `e2a_response_to_acp_jsonrpc_response` | **`E2AResponse`** → 单条 JSON-RPC **响应**对象（`result` 或 `error`）；不适用时返回 `None` |
| `e2a_response_to_a2a_stream_payload` | **`E2AResponse`**（`a2a.stream_event`）→ A2A **`StreamResponse`** 形 JSON（四选一）；不适用时返回 `None` |

---

## 9. 序列化与兼容键

- `E2AEnvelope.to_dict()` / `from_dict(data)`
- **只读兼容**：`channel_id`→`channel`，`req_method`→`method`，`metadata`→`channel_context`（仅当 `channel_context` 为空），`binding`→`provenance`（见上）
- **可选**：若 JSON 顶层仍存在旧键 **`payload`**（对象），其键会**合并进 `params`**（不覆盖 `params` 已有键），便于极少数遗留载荷；**新协议不应再发顶层 `payload`**。

---

## 10. 替代 `AgentRequest` 的字段对应

| AgentRequest | E2AEnvelope |
|--------------|-------------|
| `request_id` | `request_id` |
| `channel_id` | `channel` |
| `session_id` | `session_id` |
| `req_method` | `method` |
| `params` | `params` |
| `is_stream` | `is_stream` |
| `timestamp`（float） | `timestamp`（字符串，自动规范化） |
| `metadata` | 目标态：映射进规范化字段；兼容：`from_dict`→`channel_context` |

---

## 11. 示例（JSON 形状）

### 11.1 网关规范化后 → AgentServer（聊天，流式）

```json
{
  "protocol_version": "1.0",
  "request_id": "req_abc_01",
  "session_id": "sess_xyz",
  "channel": "web",
  "method": "chat.send",
  "is_stream": true,
  "timestamp": "2026-03-28T12:00:00+00:00",
  "identity_origin": "user",
  "user_id": "u_001",
  "params": {
    "content": "你好",
    "query": "你好",
    "mode": "agent",
    "work_mode": "work"
  },
  "provenance": {
    "source_protocol": "e2a"
  }
}
```

使用 E2A 协议时建议同时发送 `mode` 与 `work_mode`。

`channel_context` 可省略（空对象序列化时可不出现或 `{}`）。

### 11.2 旧 `AgentRequest` 形状（`from_dict` 可读）

```json
{
  "request_id": "req_legacy_1",
  "channel_id": "feishu",
  "session_id": "sess_feishu_1",
  "req_method": "chat.send",
  "is_stream": true,
  "timestamp": 1774524781.15,
  "params": {
    "content": "查桌面文件",
    "query": "查桌面文件",
    "mode": "agent",
    "work_mode": "work"
  },
  "metadata": {
    "feishu_open_id": "ou_xxx",
    "message_id": "om_xxx"
  }
}
```

解析后：`channel`=`feishu`，`method`=`chat.send`，`timestamp` 变为 RFC 3339 字符串；若未单独映射，`metadata` 会进入 `channel_context`（迁移期）。**目标态**应在 Gateway 把 `feishu_open_id` 等写入 `user_id` / `message_id` 等，并尽量清空 `channel_context`。

### 11.3 ACP 转入（逻辑示例，由 `envelope_from_acp_jsonrpc` 构造）

- `method` = `"session/prompt"`
- `jsonrpc_id` = `42`
- `params` = `{ "session_id": "s1", "prompt": [...] }`
- `provenance.source_protocol` = `"acp"`，`details` 含 `jsonrpc_method` 等

### 11.4 导出 ACP JSON-RPC（`envelope_to_acp_jsonrpc_call` 输出形状）

```json
{
  "jsonrpc": "2.0",
  "id": 42,
  "method": "session/prompt",
  "params": {
    "session_id": "s1",
    "prompt": [{"type": "text", "text": "hi"}]
  }
}
```

仅当信封 `method == "session/prompt"` 且 `params` 中尚无 `prompt` 时，`merge_params_to_acp_prompt` 才会根据 `content_blocks` 或 `text`/`content`/`query` 补全 `prompt`。

### 11.5 `session/prompt` + 多模态（全在 `params`）

```json
{
  "method": "session/prompt",
  "session_id": "s1",
  "jsonrpc_id": 1,
  "params": {
    "content_blocks": [
      {"type": "text", "text": "请描述这张图"},
      {"type": "image", "mime_type": "image/png", "data": "<base64 omitted>"}
    ]
  }
}
```

经 `merge_params_to_acp_prompt` 后，`params` 会多出与 `content_blocks` 等价的 `prompt`（若原本无 `prompt`）。

---

## 12. E2A 响应协议（`E2AResponse`）

Agent → 网关 → 客户端的**每一条**出站记录（含流式多帧）使用 **`E2AResponse`** 表达，与 **`E2AEnvelope`** 字段命名对称（`snake_case`、RFC 3339 `timestamp`、复用 **`E2AProvenance`**）。

### 12.1 三层结构

| 层级 | 名称 | 说明 |
|------|------|------|
| **L1** | 响应信封 | 关联 id、顺序、流结束、状态、出处 |
| **L2** | 判别载荷 | **`response_kind`** + **`body`**（由 kind 约束） |
| **L3** | `projections`（可选） | `acp` / `a2a` 键下存放已组装的对外协议 JSON，**仅辅助**；业务解析**不得**依赖 L3 作为唯一真源 |

### 12.2 `is_final` 与 `status`

- **`is_final`**：`true` 表示同一 **`request_id`** 下**不再**会有后续 **`E2AResponse`** 记录。仅表示传输序列结束，**不**表示业务一定成功（失败帧也可 `is_final: true`）。
- **`status`**：取 **`constants.E2A_RESPONSE_STATUS_*`**（`succeeded` / `failed` / `in_progress`）。当 **`status == failed`** 时，**`response_kind`** 应为 **`e2a.error`**（若同时使用 `acp.jsonrpc_error` 作投影，以本文 **§12.6** 为准）。

### 12.3 不变量（规范）

- 同一 **`request_id`**：**`sequence`** 从 **0** 起严格递增（0, 1, 2, …）。
- 正常结束：**恰好一条**记录的 **`is_final`** 为 **`true`**。
- 异常（对端断连、进程崩溃）：可能**无法**发送 `is_final: true`；实现上应通过超时与连接状态补偿，本文不强制「必须补发结束帧」。

Gateway 消费仅用于结束传输的 `is_complete: true` 标记，不将其发布为客户端业务事件。
该标记可以携带 Runtime 注入的 `execution_id`，仍不得生成额外的空 `chat.final`。
显式声明 `event_type` 的业务事件（包括空内容的 `chat.final`）继续转发；携带正文、错误或其他业务字段的载荷不按此标记丢弃。
带 `execution_id` 的结束标记经 server push 到达时，仅消费该标记，不取消仍在运行的 RPC 流。不带 `execution_id` 的原有终止标记继续保留取消对应流的行为。

### 12.4 L1：信封字段表

| 字段 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `protocol_version` | string | 是 | 与请求一致；默认 `1.0` |
| `response_id` | string | 是 | 本记录唯一 id（建议 UUID） |
| `request_id` | string | 是 | 回显请求；流式 chunk 对齐 |
| `sequence` | integer | 是 | 同 `request_id` 下从 0 递增 |
| `is_final` | boolean | 是 | 最后一帧为 `true` |
| `status` | string | 是 | `succeeded` / `failed` / `in_progress` |
| `response_kind` | string | 是 | 见 **§12.5**；运行时以 **`constants.E2A_RESPONSE_KINDS`** 为准 |
| `timestamp` | string | 是 | RFC 3339 UTC；本记录生成时刻 |
| `provenance` | object | 是 | **`E2AProvenance`**（与请求相同结构） |
| `body` | object | 是 | L2 载荷 |
| `jsonrpc_id` | string / number / null | 否 | 回显 ACP JSON-RPC `id` |
| `correlation_id` | string | 否 | 分布式追踪 |
| `task_id` / `context_id` / `session_id` / `message_id` | string | 否 | 与请求信封同义 |
| `is_stream` | boolean | 否 | 是否对应流式请求（回显或推断） |
| `identity_origin` | string | 否 | 默认倾向 **`agent`**（响应来自 Agent） |
| `channel` / `user_id` / `source_agent_id` | 同请求 | 否 | 回显 |
| `method` | string / null | 否 | 回显请求的 `method`（含心跳 `null`） |
| `metadata` | object | 否 | **通道/业务自定义**键值字典；与旧版 **`AgentResponse.metadata`** 对齐；**协议转换失败**时可临时写入兜底。**AgentServer→Gateway WebSocket** 整包旧 JSON 使用 **`constants.E2A_WIRE_LEGACY_AGENT_RESPONSE_KEY`** / **`E2A_WIRE_LEGACY_AGENT_CHUNK_KEY`**（`_e2a_wire_legacy_*`），与业务自定义键建议用通道前缀区分 |
| `projections` | object | 否 | L3：`acp`、`a2a` 可选键，值为任意 JSON |
| `channel_context` / `a2a_metadata` / `acp_meta` | object | 否 | 与请求对称的溢出槽；**注意**：与 **`metadata`** 分工不同——`a2a_metadata` / `acp_meta` 仅 ACP/A2A 互操作，`metadata` 为通用业务与兜底 |

### 12.5 L2：`response_kind` 与 `body` 要点

运行时以 **`constants.E2A_RESPONSE_KINDS`** 为准；`body` 为 **dict**，下列为规范性说明。

| `response_kind` | `body` 要点 |
|-----------------|-------------|
| `e2a.complete` | **`result`**：业务结果对象（与请求的 **`params`** 哲学对称，避免无关键散落 L1） |
| `e2a.chunk` | **`delta_kind`**：`text` / `reasoning` / `tool` / `custom`；**`delta`**：字符串或结构化对象；可选 **`mime_type`** |
| `e2a.error` | **`code`**、**`message`**、**`details`**；可选 **`external`**：`{ "protocol": "acp"\|"a2a", "type": string, "payload": object }` |
| `acp.session_update` | 贴近 ACP `session/update` 通知负载；**`sessionUpdate`** 等字段与 **`ACP_SESSION_UPDATE_KINDS`** 对齐 |
| `acp.prompt_result` | 对应 `session/prompt` 的 JSON-RPC **`result`**（如 `stop_reason`、可选 `usage`、`_meta`） |
| `acp.jsonrpc_error` | 等价 JSON-RPC **`error`** 语义：`code`、`message`、可选 `data`（与 **`e2a.error`** 并存时：**内核**以 **`e2a.error`** 表达失败；**`acp.jsonrpc_error`** 可作 L3 或专用 kind 仅供 ACP 边界） |
| `a2a.task` | A2A **`Task`** 形对象；JSON 键名与官方 proto 的 JSON 映射一致（**snake_case**，与 `spec/a2a.proto` 字段对应） |
| `a2a.message` | A2A **`Message`** 形对象（同上） |
| `a2a.stream_event` | **`branch`**：`task` / `message` / `status_update` / `artifact_update`（常量 **`E2A_A2A_STREAM_BRANCHES`**）；**`payload`**：对应分支对象 |
| `ext` | **`ext_method`** + **`params`**（与请求 `ext` 对称） |

**推荐策略**：网关 / AgentServer **内部**优先使用 **`e2a.complete`** / **`e2a.chunk`** / **`e2a.error`**；在出口适配层生成 **`acp.*`** / **`a2a.*`** 或写入 **`projections`**。

### 12.6 与 ACP / A2A 的映射（摘要）

- **ACP**：JSON-RPC 响应由 **`jsonrpc_id`** + **`acp.prompt_result`**（`result`）或 **`e2a.error`** / **`acp.jsonrpc_error`**（`error`）映射；**`acp.session_update`** 对应 **`session/update`** 通知的 **`params`**。详见 **`e2a_response_to_acp_jsonrpc_response`**（§8）。
- **A2A**：**`a2a.stream_event`** 与 **`StreamResponse`** 四分支一一对应；**`e2a_response_to_a2a_stream_payload`** 产出单事件 JSON。 **`a2a.task`** / **`a2a.message`** 对应 SendMessage 两种返回。

### 12.7 日志建议（如 `E:\logs`）

- **一行一条**完整 **`E2AResponse`** JSON，便于检索与按 **`sequence`** 重放。
- 每条至少含 **`request_id`**、**`response_id`**、**`sequence`**、**`is_final`**、**`response_kind`**、**`timestamp`**。
- 勿记录 **`bearer_token`**、完整模型输出中的敏感内容；大 **`body`** 可将来扩展 **`body_ref`**（本版未定义）。
- 逐帧方向日志（`[E2A][out]` 等）属热路径，默认收敛到 DEBUG；级别约定见 [日志参考](logging.md)。

### 12.8 示例：流式两帧 + 结束帧

```json
{"protocol_version":"1.0","response_id":"r1","request_id":"req_1","sequence":0,"is_final":false,"status":"in_progress","response_kind":"e2a.chunk","timestamp":"2026-03-29T12:00:00+00:00","provenance":{"source_protocol":"e2a"},"body":{"delta_kind":"text","delta":"你好"}}
```

```json
{"protocol_version":"1.0","response_id":"r2","request_id":"req_1","sequence":1,"is_final":false,"status":"in_progress","response_kind":"e2a.chunk","timestamp":"2026-03-29T12:00:01+00:00","provenance":{"source_protocol":"e2a"},"body":{"delta_kind":"text","delta":"世界"}}
```

```json
{"protocol_version":"1.0","response_id":"r3","request_id":"req_1","sequence":2,"is_final":true,"status":"succeeded","response_kind":"e2a.complete","timestamp":"2026-03-29T12:00:02+00:00","provenance":{"source_protocol":"e2a"},"body":{"result":{"content":"你好世界"}}}
```

与 **`E2A-AgentRequest-log-migration.md`** 中的请求日志收编可对照：响应侧将来可同样约定统一前缀与单行 JSON。

---

### 团队暂停的受理与结果

Web `chat.interrupt` 的 `accepted=true` 只表示请求已受理。普通团队会话的暂停结果由
Gateway 在收到 AgentServer 回包后通过 `chat.interrupt_result` 通知。Gateway 仅在外层
`ok=true`、暂停结果 `success=true`，且 `work_stopped` 存在时为 `true` 的情况下，清理发起
暂停时记录的目标流。旧版回包可省略 `event_type`、`intent` 和 `work_stopped`。类型标记
为 `null` 时按缺省处理；非空的 `event_type` 或 `intent` 必须分别为 `chat.interrupt_result` 或 `pause`。
带 `target_request_id` 的定向请求、定向停止结果（带有 `target_request_id` 或 `stop_confirmed`）
及仅撤销排队请求的回包（`queued=true`）不确认团队暂停。拒绝、超时和无法确认的回包不触发撤流。
未确认暂停时，回执明确返回 `work_stopped=false` 和 `resumable=false`，避免客户端冻结仍在运行的任务。
成功时保留服务端的 `outcome`、`has_active_task` 和 `resumable`；旧版回包缺少任务状态时，
仅按清理时仍在运行且与快照匹配的执行流推断，旁观订阅和只读流不计入。定向停止仅在目标 ID 一致且服务端确认时报告成功，
回执包含 `target_request_id` 和 `stop_confirmed`，不改变团队的暂停状态。

同一会话随后发起取消、恢复、再次暂停或新一轮执行后，即使新轮已经结束，网关也不再发布旧暂停的会话级结果或空闲事件。
发起旧暂停的 HTTP 请求仍会收到不含 `event_type` 的最终响应，避免客户端重放过期事件。
确认暂停时，网关单独结束被清理请求的 SSE 回复，保留新轮回复和会话直播订阅。Web 会话忙闲状态由 AgentServer 提供。

## 13. 安全建议

- 优先 `credential_ref` / `api_key_ref`，由网关换票；日志勿完整打印 `bearer_token`。
- 跨域使用 TLS 与最小权限。

---

*本文与 `e2a/models.py`（`E2AEnvelope`、`E2AResponse`）同步维护。*

## 变更记录

- v0.2.4b3：`agent.fast` 与 `agent.plan` 模式合并为 `agent` 模式，新增 `work_mode` 字段；Web 模式下 `agent.plan` + `work_mode` 会开启硬规划模式。
---

## 返回导航

- [返回文档首页](../../README.md)
- [返回项目首页](../../../README.zh.md)
