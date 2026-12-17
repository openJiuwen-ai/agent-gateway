# 传输边界事件与连接 Ops

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | `S_12 / gateway-transport-events-and-ops` |
| 所属模块 | `agent_gateway/extensions_v2/{models,core_handlers/gateway_core,bootstrap,runtime,__init__,assembly}.py`、`agent_gateway/extensions_v2/handler_ops/gateway_ops.py`、`agent_gateway/channel_manager/web/{web_connect,ws_connection_adapter}.py` |
| 设计依据 | [运行时规约](S_01_gateway-extension-runtime.md)、[F_18](../features/F_18_gateway-transport-events.md) |
| 最近一次修订日期 | 2026-12-02 |
| 契约状态 | 已实现；传输边界事件与 `ops.gateway.*` 的契约维护位置 |

本文维护 `gateway.connect`、`gateway.response`、`gateway.frame`、`gateway.stream`、`gateway.reconnect`、`gateway.heartbeat`
六个传输边界事件，以及 `ops.gateway.connections / identity / send / close` 的对外契约。
`gateway.request`、`gateway.handshake`、`gateway.disconnect` 的原有语义仍由 [S_01](S_01_gateway-extension-runtime.md) 维护。

## 1. 通用规则

- 每个事件都由 `gateway_core.build_gateway_lifecycle_core_handlers()` 提供 CORE 默认处理器，默认返回“保持原生行为”。
- 没有任何已安装包声明该事件时，运行时直接短路回原生路径，不运行总线。
- 触发超时或处理器异常一律 fail open：连接放行、响应转发、原始帧接受、流式块转发、重连放行；心跳只记录日志。
- 决策值是普通字符串，包只需 import `agent_gateway.extensions_v2.models` 即可使用。
- 事件名满足 `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`；重复注册返回 `EVENTS_REGISTRATION_INVALID`。

## 2. 事件契约

| 事件 | 输入 | 输出 | CORE 默认 |
| --- | --- | --- | --- |
| `gateway.connect` | `GatewayConnectInput` | `GatewayConnectOutput` | `allow`；不下发 `welcome`、不写 `context` |
| `gateway.response` | `GatewayResponseInput` | `GatewayResponseOutput` | `forward` |
| `gateway.frame` | `GatewayFrameInput` | `GatewayFrameOutput` | `allow` |
| `gateway.stream` | `GatewayStreamInput` | `GatewayStreamOutput` | `forward` |
| `gateway.reconnect` | `GatewayReconnectInput` | `GatewayReconnectOutput` | `allow` |
| `gateway.heartbeat` | `GatewayHeartbeatInput` | 无 | 观察后忽略，不改变广播 |

### 2.1 `gateway.connect`

连接注册完成后触发，发生在任何业务帧之前。

| 字段 | 含义 |
| --- | --- |
| `connection_id` | 连接标识；连接级别事件的必填键 |
| `session_id` / `user_id` / `auth_session_id` | 连接建立时可得的会话与业务身份 |
| `app_id` / `agent_mode` / `agent_id` | 连接的路由作用域 |
| `remote` / `path` / `query` / `headers` | 传输侧事实，键统一小写 |

| 输出字段 | 含义 |
| --- | --- |
| `decision` | `allow` 或 `deny`；`deny` 以 `close_code` 关闭该连接 |
| `close_code` | 默认 `1008` |
| `context` | 写入该连接的 `connection_context`，后续 `GatewayRequestInput.connection_context` 只读可见 |
| `welcome` | `event` 帧名与载荷，在连接建立后下发一次 |
| `meta` | 处理器自定义信息，不透传给浏览器 |

### 2.2 `gateway.response`

每个出站 `res`/`event` 帧入队前触发。

| 输出字段 | 含义 |
| --- | --- |
| `decision` | `forward` 保留原帧；`replace` 用结果字段改写；`drop` 丢弃 |
| `payload` | `replace` 时的完整载荷 |
| `error` / `code` | `replace` 时的失败信息 |

`replace` 是整帧替换，不由运行时与旧载荷合并；需要保留旧字段的处理器必须自行回填。

### 2.3 `gateway.frame`

原始入站帧在 JSON 解析前触发。输入只暴露 `connection_id`、`size_bytes`、`preview`、`transport`、`remote`，
不提供原始内容，避免在解析前处理不可信结构。

| 输出字段 | 含义 |
| --- | --- |
| `decision` | `allow` 继续解析；`drop` 静默丢弃；`close` 以 `close_code` 关闭 |
| `close_code` | 默认 `1008` |
| `meta` | 处理器自定义信息 |

### 2.4 `gateway.stream`

每个流式 `chat.delta` 块在扇出前触发。

| 输出字段 | 含义 |
| --- | --- |
| `decision` | `forward` 原样转发；`replace` 局部改写；`drop` 丢弃该块；`stop` 结束流 |
| `delta` | `replace` 时覆盖到原 payload 上的增量字段 |
| `final` | `stop` 时合并进终结块的字段 |

`replace` 以原 payload 为基底合并 `delta`，保留 `event_type`、`seq` 等帧结构字段；
处理器不应把 `delta` 当作完整 payload。`stop` 与 `replace` 都不得改变 `chat.delta` 的事件名。

### 2.5 `gateway.reconnect`

连接重绑已有会话时、注册前触发。

| 输出字段 | 含义 |
| --- | --- |
| `decision` | `allow` 或 `deny`；`deny` 以 `close_code` 关闭新连接 |
| `bind_session_id` | 改绑到的会话 id；为空时保持原绑定 |
| `close_code` | 默认 `1008` |

### 2.6 `gateway.heartbeat`

心跳广播前触发，只用于观察；没有输出，也不允许改变广播内容或连接状态。

### 2.7 超时预算

| 事件 | 常量 | 预算 |
| --- | --- | --- |
| `gateway.connect` | `CONNECT_TIMEOUT_S` | 2.0 s |
| `gateway.response` | `RESPONSE_TIMEOUT_S` | 0.05 s |
| `gateway.frame` | `FRAME_TIMEOUT_S` | 0.005 s |
| `gateway.stream` | `STREAM_TIMEOUT_S` | 0.01 s |
| `gateway.reconnect` | `RECONNECT_TIMEOUT_S` | 2.0 s |
| `gateway.heartbeat` | `HEARTBEAT_TIMEOUT_S` | 0.05 s |

超时都属于 fail open；`gateway.frame` 与 `gateway.stream` 位于热路径，预算显著低于连接级事件。

## 3. 连接声明与生命周期

- `gateway.connect` 由连接建立钩子触发；运行时尚未激活时，连接的第一条业务帧会补一次声明。
- 两条通路共用同一 WeakSet 去重：只有真正下发成功后，连接才被标记为已声明。
- 运行时未激活时不做标记，避免启动竞态导致该连接永远收不到声明。
- `gateway.disconnect` 在连接清理前触发，携带 `session_ids`、`user_id`、`routing_key`、`close_code`、`reason`、`lifetime_ms`；
  这些字段不改变清理顺序。

## 4. `ops.gateway.*` 契约

| 方法 | 签名 | 语义 |
| --- | --- | --- |
| `gateway.request` | `(request: GatewayRequestInput) -> object` | 触发 `gateway.request`，语义见 S_01 |
| `gateway.connections` | `(user_id: str \| None = None) -> list[dict]` | 只读连接快照，默认限定为调用者本人 |
| `gateway.identity` | `(connection_id: str \| None = None) -> dict` | 读取连接身份；不传时读取来源连接 |
| `gateway.send` | `(connection_id: str, event: str, payload: Mapping \| None = None) -> dict` | 向连接推送一个 `event` 帧；不允许 `res` |
| `gateway.close` | `(connection_id: str, code: int = 1000, reason: str = "") -> dict` | 以白名单关闭码关闭连接 |

`gateway.connections` 返回项字段：`connection_id`、`user_id`、`session_id`、`app_id`、`agent_mode`、`agent_id`。

`gateway.identity` 返回字段：

| 字段 | 含义 |
| --- | --- |
| `connection_id` | 查询的连接 id |
| `user_id` | 该连接的业务身份；未知连接为 `None` |
| `claims` | 握手声明；未接线时为空对象 |
| `found` | 连接是否在线；未知连接为 `false` |
| `identity_source` | `verified`（握手校验身份）、`upstream-declared`（自述身份）或 `none` |

未知连接绝不返回调用者自己的身份；调用方必须用 `found=false` 区分“不存在”和“属于他人”。

### 4.1 授权

- 调用者身份来自**发放该 `ops` 的激活实例**及其来源连接，不使用 `session` metadata 中可自述的 `user_id`。
- 来源连接取激活记录的 `connection_id`，缺失时回退到 `trusted_connection(ops)`；仍无法确定则拒绝。
- 操作自身连接始终允许。
- 跨连接操作要求来源与目标都是 `identity_source="verified"` 且 `user_id` 相同；任一为 `upstream-declared` 时拒绝。
- 激活已释放（卸载、重载替换、停机）时，四个方法一律拒绝；查询方法返回空视图，命令方法返回 `INACTIVE_PACKAGE`。

### 4.2 错误码

| 字段 | 产生位置 | 含义 |
| --- | --- | --- |
| `UNAVAILABLE` | 四个方法 | 运行时未装配 |
| `INACTIVE_PACKAGE` | 四个方法 | 发放 Ops 的激活已释放或不是当前实例 |
| `FORBIDDEN` | 四个方法 | 无来源连接、来源连接无业务身份，或不满足跨连接授权 |
| `CONNECTION_NOT_FOUND` | `send` / `close` | 目标连接不存在或已关闭 |
| `INVALID_EVENT` | `send` | `event` 为空或非字符串 |
| `INVALID_PAYLOAD` | `send` | 载荷不能转换为 JSON 对象 |
| `PAYLOAD_TOO_LARGE` | `send` | 序列化后超过 `MAX_OPS_EVENT_BYTES`（256 KiB） |
| `INVALID_CLOSE_CODE` | `close` | 不在 `1000`、`1001`、`1008`、`1011` 内 |
| `UNSUPPORTED` | `send` / `close` | 通道没有提供发送或关闭能力 |

成功统一返回 `{"ok": true, "code": null}`；`gateway.connections` 与 `gateway.identity` 不返回错误码，以空列表或 `found=false` 表达。

## 5. 不变量

1. 未注册传输事件时不进入总线，原生路径不受影响。
2. CORE 默认处理器只做类型校验并保持原生行为。
3. 超时与异常不得阻断连接、响应、原始帧、流式块或重连。
4. `gateway.connect` 写入的 `connection_context` 对后续帧只读。
5. 连接声明在两条装配通路之间最多下发一次，且只在真正下发后标记。
6. 连接 Ops 的能力随激活释放而失效，不因同名包重新激活而恢复。
7. 跨连接操作只允许握手校验身份之间的同主体访问。
8. `gateway.close` 只接受白名单关闭码；`gateway.send` 只发送 `event` 帧。
