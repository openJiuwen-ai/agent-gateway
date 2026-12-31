# 架构说明

本文解释 Agent Gateway 的定位、数据流、模块划分与关键设计决策。

## 定位

系统采用分离部署：**Gateway + AgentServer**。

- **Gateway**：面向客户端与 IM 平台的接入层，负责多频道接入、请求归一化、路由、会话绑定、定时任务调度、心跳与健康检查。
- **AgentServer**：执行层，负责 Agent 循环、模型调用、工作区读写、工具沙箱与文件落盘。

Gateway 对 Agent 执行是无状态的：所有涉及工作区、模型凭据和工具沙箱的操作都由 AgentServer 完成。

## 数据流

```text
 Web UI / TUI / ACP / IM 频道
              │  WebSocket 帧、IM 事件等
              ▼
     Agent Gateway
       ├─ MessageHandler + ChannelManager
       ├─ WebChannel（uvicorn）/ TUI route
       ├─ Cron scheduler · heartbeat · health check
       └─ southbound
           ├─ WebSocket → 固定地址或 ADX 沙箱中的 AgentServer
           └─ HTTP/SSE  → Runtime 选定的 AgentServer Pod
```

一条客户端请求的典型路径：

1. 频道接收原始消息（WebSocket 帧、IM 平台事件等）。
2. Gateway 将消息归一化为统一的 E2A 请求字段（`user_id`、`message_id`、`params`、会话信息等）。
3. `MessageHandler` 解析命令与路由信息，`ChannelManager` 维护频道与会话绑定。
4. `MessageHandler` 将请求交给启动时装配的南向客户端。客户端选择目标，调用对应的连接收发消息。
5. Gateway 将响应投影回原频道（WebSocket 事件、IM 消息、ACP/A2A 响应等）。

E2A 的字段定义见[E2A 协议参考](../reference/e2a-protocol.md)。

## 跟踪一条南向流式消息

以 `chat.send` 为例。查**谁决定发给哪个实例**，先看 `southbound/orchestration/` 下的场景客户端。
它按需调用 `control/` 读取地址、操作沙箱或向 Runtime 请求路由。查**报文有没有写出去**，看 `southbound/data/` 下的连接。

**启动时选客户端。** [application/services.py](../../../agent_gateway/application/services.py) 调用
[assemble_client](../../../agent_gateway/southbound/orchestration/assembly.py)，再将客户端传给 `MessageHandler`。
[mode.py](../../../agent_gateway/southbound/orchestration/mode.py) 决定使用扩展客户端还是构建固定直连。
显式指定 `GATEWAY_AGENT_CLIENT_MODE=runtime` 时，缺少有效的 Runtime 客户端会导致启动失败。

**收到消息后分发。** 从 [MessageHandler._process_stream_impl](../../../agent_gateway/message_handler/message_handler.py)
中的 `self.agent_client.send_request_stream(env)` 开始。如果编辑器跳到 `AgentServerClient` 的抽象方法，
看同一文件中的 [SouthboundAgentClient.send_request_stream](../../../agent_gateway/southbound/client.py)。
三条路径都先经过 `gateway.southbound_dispatch`。扩展直接返回结果或拒绝请求时，可以跳过默认发送。
默认流式路径由 `_execute_dispatch_native` 调用具体客户端的 `_send_request_stream_native`。

| 场景 | 从哪个文件看请求顺序 | 目标与传输 |
| --- | --- | --- |
| 个人版、企业版固定直连 | [static/client.py](../../../agent_gateway/southbound/orchestration/static/client.py) 中的 `StaticAgentClient` | `StaticRouter` 解析固定地址，`StaticWebSocketTransport` 复用该地址的 WebSocket |
| 一体机 ADX | `AdxRouterClient` 继承 [managed/router.py](../../../agent_gateway/southbound/orchestration/managed/router.py) 中 `ManagedRouter` 的发送方法 | `_resolve_agent` 取得实例，`_get_ws_client` 按沙箱取连接，按需同步渠道配置后发送聊天请求 |
| 企业版 Runtime 路由 | `RuntimeRoutedAgentClient` 继承 [delegated/router.py](../../../agent_gateway/southbound/orchestration/delegated/router.py) 中 `DelegatedRouter` 的发送方法 | `_route_with_retry` 向 Runtime 取得 Pod 地址，`_stream_with_touch` 在保活期间由 Gateway 直接向 Pod 发 HTTP 请求并读取 SSE |

**确认实际发送。** 在 [websocket.py](../../../agent_gateway/southbound/data/websocket.py) 的
`WebSocketConnection._send_wire_payload` 看 `ws.send`。一体机可能先发送渠道配置，用 `method` 和 `request_id` 区分两次写入。
Runtime 路径看 [http_sse.py](../../../agent_gateway/southbound/data/http_sse.py) 中 `HttpSseConnection.send_request_stream` 的
`http.stream`。命中写入位置后，还要检查异常和响应，才能判断请求是否成功。

**流结束或取消时**，公共分发在 `finally` 中调用 [ManagedStream._finish()](../../../agent_gateway/extensions_v2/business_streams.py)
关闭源流。关闭本地流和向 AgentServer 发送 `chat.interrupt` 是两个操作。

- 固定直连和 ADX 的 `WebSocketConnection._request_exchange` 清理本次请求的响应队列，连接可继续复用。
- ADX 的 `ManagedRouter` 还会在 `finally` 中按 `expected_agent_id` 释放本次活动引用，沙箱可以继续服务其他请求。
- Runtime 的 `_stream_with_touch` 移除本次流记录并释放本次保活引用。Team 后台任务仍可继续持有会话亲和。

## 模块划分

| 模块 | 职责 |
| --- | --- |
| `app_gateway.py`、`startup/`、`application/`、`transport/` | 进程入口、装配根、分阶段启停编排与 uvicorn 监听管理 |
| `channel_manager/`、`im_pipeline/`、`message_handler/` | 北向频道注册与惰性加载（`web/`、`tui/`、`im_platforms/`、`protocol/`）、IM 入站/出站媒体管道、命令与会话处理 |
| `routing/`、`southbound/` | E2A 转发、会话与路由绑定、南向传输与编排（Static / Managed / Delegated）及内部契约 |
| `cron/`、`heartbeat/`、`health_check/`、`config_poll/`、`hooks/`、`runtime/` | 定时任务存储与调度、心跳与健康检查、配置轮询、生命周期钩子与运行时共享模型 |
| `storage/`、`storage_assembly/`、`config/` | Persistent / Ephemeral 存储屏蔽层、按版本形态装配与配置 Repository |
| `auth/`、`enterprise/` | 统一认证闸门与会话凭据、企业版控制/数据平面及 `is_enterprise()` 边界 |
| `extensions/`、`extensions_v2/` | V1 场景扩展（AgentOS、ADX 等）与 V2 扩展运行时及 WebUI 宿主桥接 |
| `common/`、`resources/` | 无状态公共工具（环境变量、配置、日志、TLS、密钥持久化等）与内置静态资源 |

## 启动顺序

1. 解析 `--dotenv` 和环境变量，按需准备工作区和默认配置。
2. 读取 `config-gateway.yaml`，解析 `channels` 与 `health_check`。
3. 获取工作区单实例锁。鸿蒙托管模式由外壳保证单实例，Gateway 只写入进程信息。
4. 装配并启动南向客户端。固定直连建立 WebSocket，失败时按 `AGENT_CONNECT_RETRY` 重试。ADX 和 Runtime 客户端启动时无需预先连接某个用户的沙箱或 Pod。
5. 启动 cron 调度器、心跳与健康检查、WebChannel 与 TUI 路由。
6. 按 `channels` 中的条目惰性加载 IM 频道及其依赖。

## 出站目标模型

交互式通道（Web / TUI / ACP）的普通定向投递按**请求级 > 连接级 > 会话级**解析，
命中开放连接即短路。显式广播与团队分发有独立策略；Web 团队事件先查 `RoutingTarget`，响应先查请求连接。

| 目标类型 | 权威来源 |
| --- | --- |
| 请求级 | Web 的 `metadata.ws_id`、TUI 的请求级关联条目、ACP 的请求上下文 |
| 连接级 | `routing_target.delivery.ws_id` 等物理连接标识 |
| 会话级 | 会话 id / routing key 对应的开放连接 |

解析结论是只读的四种结果，仅用于诊断日志与测试断言，不改变 `channel.send` /
`dispatch_to_session` 的返回契约：

- `delivered`：已向解析出的目标投递。
- `no_target`：解析不到任何候选。
- `ambiguous`：同一级解析出多个互不兼容候选，**一律不投递**，不任取其一。
- `disconnected`：原目标已断开，且没有符合续投条件的目标。

不变式：

- 请求级目标失效时，优先使用 A4P 改绑或同一主体、同一会话的重连后继连接。宽限期限制后继认领，
  不会中断已认领且仍持有该会话的在线连接。
- Web 无显式团队目标且无法继承原请求时，后台心跳事件只投给唯一符合身份的 WebSocket，
  无匹配或有歧义就丢弃。其他响应和事件仅在会话的 deferred 后台轮次登记有效时，
  才可按帧身份回退到会话订阅者。普通断连不会触发会话广播。
- 任何一级都不得跨用户、跨会话兜底。
- 无 `session_id` 的广播只允许显式策略（cron 推送、cron 状态、健康检查 relay、主动通知），
  不作为解析失败的兜底。

## 场景基线

`channel_manager/catalog.py` 是唯一通道事实清单（纯数据），仓库工具
`scripts/northbound_support_matrix.py` 在其之上形成只读场景视图：由
`JIUWENSWARM_RUNTIME_PROFILE` / `JIUWENSWARM_EDITION` 判定当前场景（AgentOS 优先，
其次企业版，否则个人版），再给出每个通道族的支持状态与第一轮重构的归一进度。
该工具不随包发布，不 import 通道实现，不触发装配或启停；目录登记不等于场景完整支持，
受限组合（如 AgentOS 下的 IM、个人/企业下的代理通道、企业下的普通 A2A）保持明确状态。
完整矩阵见[北向通道支持矩阵](../reference/northbound-support-matrix.md)。

### 企业版 Runtime 委托客户端

设置 `GATEWAY_AGENT_CLIENT_MODE=runtime` 后，Runtime 扩展仍装配
[`RuntimeRoutedAgentClient`](../../../agent_gateway/extensions/runtime_management_extension/runtime_routed_client.py)，
由它注入鉴权、信封准备、HTTP 客户端工厂和链路配置。
要跟踪单次或流式发送，请看它的父类
[`DelegatedAgentClient`](../../../agent_gateway/southbound/orchestration/delegated/client.py)。

普通单次请求（如 `session.list`）走 `_send_routed_unary`，流式聊天走 `_send_request_stream_native`。两者都进入
[`DelegatedRouter.resolve`](../../../agent_gateway/southbound/orchestration/delegated/router.py)。
它按 [RoutePolicy](../../../agent_gateway/southbound/orchestration/route_policy.py) 的约定为一次发送选出 Pod 地址和路由 ID。
内部的 `lookup` 只负责向 Runtime 查址和重试查询。查址超时不包括后续推送准备和 HTTP 发送。

客户端判断业务请求能否安全重发。允许重发时只重新选址一次，沿用原业务请求 ID。
单次请求收到响应后续租，创建会话时按需改绑。流式请求从选址到本次迭代结束都在同一个 `resolve` 中。
一旦交付过分片就不再重发。流结束时，客户端给最后一次成功选中的路由续租。
例如，从 Pod A 重选时如果查询失败，仍给 A 续租。流式期间的周期保活由 `_stream_with_touch` 管理。

Runtime 负责创建和回收 Pod。中断和保活恢复直接调用 `lookup`。
中断优先尝试当前会话仍在推流的 Pod，工具应答只发回调用来源。

原先用 `delegated.router.DelegatedRouter` 发送请求的代码请改用 `delegated.client.DelegatedAgentClient`。
同名的 `DelegatedRouter` 现在只负责选址，不提供发送接口。按模块名筛选日志时仍使用 `delegated.client`。

### 固定地址 WebSocket 直连

未选择 Runtime 且没有扩展提供南向客户端时，个人版和企业版都由 `StaticAgentClient` 连接配置的 AgentServer。
企业直连的单次和流式请求也会经过一次 `gateway.southbound_dispatch`。升级前请检查业务扩展的匹配条件，
已有处理器现在可以改写、接管或拒绝这部分请求。

企业版在实际发送前按当前机器人绑定覆盖专家包，无绑定时写入空列表。接管或拒绝的请求不会触发默认查询和发送。
企业直连支持断线重连，不共享本地目录，也不触发个人版的进程重启。

排查直连请求，从 [static/client.py](../../../agent_gateway/southbound/orchestration/static/client.py) 的 `_resolved_target` 跟到
[static/router.py](../../../agent_gateway/southbound/orchestration/static/router.py) 的 `StaticRouter.resolve`，查看固定地址和来源校验。
`StaticRouter` 显式继承 [RoutePolicy](../../../agent_gateway/southbound/orchestration/route_policy.py)，以 `RouteRequest` 为输入，选址结果为 `RouteSelection`。
客户端在 `async with` 内完成单次发送或读取响应流。
个人版配置了 `restart_agentserver` 回调时，由 [static/recovery.py](../../../agent_gateway/southbound/orchestration/static/recovery.py) 处理实例故障。
每轮恢复最多请求重启一次。等待替换实例就绪期间，客户端拒绝新请求，恢复后不会自动重放这些请求。

### 扩展升级与客户端选择

[mode.py](../../../agent_gateway/southbound/orchestration/mode.py) 读取客户端模式，校验配置与扩展注册。
要追踪最终用哪个客户端，从 [assembly.py](../../../agent_gateway/southbound/orchestration/assembly.py) 的 `assemble_client` 开始。
它调用同文件的 `resolve_agent_server_client`，优先使用扩展返回的客户端，仅在内置直连时调用 `websocket_factory`。
显式指定 `runtime` 时，缺少合规的 Runtime 客户端会导致启动失败。

旧转发模块 `agent_gateway.southbound.orchestration.client` 已移除。扩展或测试若使用该路径，
请从 `agent_gateway.southbound.orchestration.assembly` 导入 `assemble_client`，
从 [`agent_gateway.southbound.client`](../../../agent_gateway/southbound/client.py) 导入 `SouthboundAgentClient`。

`agent_gateway` 和 `agent_gateway.routing.agent_client` 已移除 `WebSocketAgentServerClient`。
升级前请检查扩展、脚本和测试的导入、实例化与继承。

- 仅需连接收发时，使用 `agent_gateway.southbound.data.websocket.WebSocketConnection`。它不执行公共业务分发或企业专家包预处理。
- 扩展的 `get_client()` 返回固定目标客户端时，只有在两端确实共享单用户目录时才传入 `shared_directory_layout=True`，默认不共享。

下例要求扩展在构造客户端时就知道 Gateway 启动时使用的 AgentServer 地址。`uri` 必须与该地址逐字一致。
即使只差一个末尾斜杠，`StaticAgentClient.connect()` 也会抛出 `ValueError`，Gateway 耗尽重试次数后启动失败。

Gateway 命令行入口优先使用 `--agent-server-url`，其次使用 `AGENT_SERVER_URL`，最后按 `ws://主机:端口` 拼接。
主机取 `AGENT_SERVER_HOST`，默认为 `127.0.0.1`。端口依次取 `AGENT_SERVER_PORT`、`AGENT_PORT`，默认为 `18092`。

```python
from agent_gateway.southbound.orchestration.assembly import resolve_envelope_preparer
from agent_gateway.southbound.orchestration.static.client import build_static_client

client = build_static_client(uri, prepare_envelope=resolve_envelope_preparer())
```

`get_client()` 不接收启动地址，单看环境变量可能漏掉命令行覆盖。如果扩展无法提前确定地址，可实现 `AgentServerClient`，
声明 `requires_initial_connection = True` 并沿用基类 `start()`，在 `connect(uri)` 中使用 Gateway 传入的最终地址。

- **TLS**　普通 `wss://` 可使用默认信任链。Gateway 不会把内置直连的 TLS 配置注入扩展。使用私有 CA 或双向 TLS 时，扩展需自行向 `build_static_client` 传入 `ssl_context`。
- **进程恢复**　示例未传入 `restart_agentserver`，仍支持 WebSocket 断线重连，但不会重启个人版的本地 AgentServer 进程。

直接实现 `AgentServerClient` 的扩展沿用原接口。继承 `SouthboundAgentClient` 的编排类须同时实现
`_send_request_native` 和 `_send_request_stream_native`，后者返回异步迭代器。缺少任一方法的子类无法实例化。

### 一体机的 ADX 南向客户端

[`managed.router.ManagedRouter`](../../../agent_gateway/southbound/orchestration/managed/router.py) 为普通单次请求和流式请求选取实例并持有本次引用。
扩展或测试若需要原来的托管客户端，请从
`agent_gateway.southbound.orchestration.managed.client` 导入 `ManagedAgentClient`。
`AdxRouterClient` 和 `AgentOSRouterClient` 的扩展导入路径保持不变。

在 ADX 部署中，`agentos_router` 扩展返回的 `AdxRouterClient` 直接复用 `ManagedAgentClient` 的实例管理和请求编排。
客户端与它持有的 `ManagedRouter` 共用同一个 `AgentManager`。排查一次请求时，先看
[`ManagedAgentClient`](../../../agent_gateway/southbound/orchestration/managed/client.py) 的发送入口。

| 请求 | 选址路径 | 何时归还引用 |
| --- | --- | --- |
| 普通单次请求，如项目列表 | `_send_request_native` → `ManagedRouter.resolve` | 收到响应、出错或取消时 |
| 流式聊天 | `_send_request_stream_native` → `ManagedRouter.resolve` | 流结束、提前关闭、出错或取消时 |
| 中断与清理 | `_send_request_native` → `_send_existing` → `ManagedRouter.resolve_existing` | 仅命中就绪实例时持有，退出请求时归还 |

前两种请求按 [RoutePolicy](../../../agent_gateway/southbound/orchestration/route_policy.py) 约定直接使用
`async with self._instance_router.resolve(request) as runtime`。进入时，Router 复用或创建实例，调用
[`AdxRouterClient._prepare_runtime`](../../../agent_gateway/extensions/adx/router_client.py) 按需更新网络配置。
准备成功后，客户端在 `async with` 内取得连接、同步渠道配置并发送消息。退出时，Router 归还本次引用。

准备失败时，Router 先释放引用，客户端再返回错误，不发送业务消息。中断和清理跳过准备，不会启动沙箱。
SSH 仍通过 `_resolve_agent` 取得实例，引用由中继会话持有。

业务请求、文件操作和 SSH 中继共用同一份实例记录。V2 业务扩展通过 `ops.targets()` 可以只读查询当前已验证用户的已有实例，
每条记录只含实例 ID、Agent 类型和状态。查询不会创建或唤醒实例。

## 关键设计决策

- **团队轮次与工作流分别收尾**：同一轮可并行执行多个 SwarmFlow 工作流。Gateway 和 AgentServer 按 `workflow.id` 跟踪运行状态。只要还有工作流运行、团队任务未完成、成员在忙或队长工具未返回，队长的 `chat.final` 就只是一段回复。所有工作结束后，新的队长总结才可用于推断整轮完成。显式的 `team.completed` 仍可结束轮次。
- **定时任务的部分结果**：本轮首次收到 `team.task.started` 或 `team.task.claimed` 时，即使未收到创建事件，也会跟踪该独立任务。若事件流超时或提前结束时仍有工作未完成，调度器将本次运行标为失败。若工作已结束、只缺队长总结，则仍可使用已完成工作流的有效结果。
- **按目标复用连接**。固定直连复用固定地址的 WebSocket，ADX 按沙箱复用 WebSocket。每条连接按 `request_id` 将响应分发给对应请求。Runtime 路径通过 HTTP 响应流接收对应请求的分片。
- **频道惰性加载**：只有 `channels` 中出现的频道才会初始化，未配置的频道不引入依赖、不占用连接。
- **会话与项目路由状态在 Gateway**：客户端重连或切换频道时，Gateway 保留会话、项目、工作模式与频道绑定。
- **工作区单实例**。每个工作区只允许一个 Gateway，避免 cron 重复调度。默认使用随进程退出自动释放的系统文件锁。鸿蒙应用外壳注入 `JIUWEN_HARMONY_RUNTIME=1` 时，必须先等旧进程退出再启动新进程。
- **安全边界**：WebSocket Origin 校验、`user_id` 白名单、显式剔除客户端伪造的认证键；凭据只从已认证频道转发。
- **系统任务保护**：`proactive.tick` 等系统自有任务禁止手动创建或修改。
- **执行无关性**：Gateway 不直接写用户工程目录，IM 文件经 AgentServer 落盘。

## 非目标

- 不执行 Agent 循环，不调用模型。
- 不读写用户工程目录中的业务文件。
- 不替代 AgentServer 的权限、工具与沙箱控制。

---

## 返回导航

- [返回文档首页](../../README.md)
- [E2A 协议参考](../reference/e2a-protocol.md)
- [北向通道支持矩阵](../reference/northbound-support-matrix.md)
- [命令行与环境变量](../reference/cli-and-environment.md)
