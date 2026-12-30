---
id: S_03_static-client
title: 固定目标 WebSocket 客户端规约
type: S
author: zhuyutong
author_email: zhuyutong8@huawei.com
updated: 2026-12-30
modules: [southbound/orchestration, southbound/orchestration/static]
files:
  - agent_gateway/southbound/orchestration/mode.py
  - agent_gateway/southbound/orchestration/assembly.py
  - agent_gateway/southbound/orchestration/route_policy.py
  - agent_gateway/southbound/orchestration/static/client.py
  - agent_gateway/southbound/orchestration/static/router.py
  - agent_gateway/southbound/orchestration/static/recovery.py
---

# 固定目标 WebSocket 客户端规约

## 选择与装配

- `mode.py` 的 `read_agent_client_mode()` 仍返回去除首尾空白、转成小写的字符串，保留未知值。旧路径显式导入 `resolve_agent_server_client` 时按需转发到 `assembly.py`，单独读取模式不加载装配模块。
- 启动冲突校验和客户端装配使用 `DeploymentProfile.requested_mode`。每份画像从自己的 `client_mode` 派生并复用枚举，旧调用方仍可传字符串。Runtime 扩展注册、加载异常处理和企业用户面鉴权使用 `read_requested_mode()`，在原有调用时机读取环境。两条路径共用 `RequestedMode.parse`。
- 空值、`websocket` 和未知值均优先使用已注册扩展。显式 `runtime` 仅允许企业版使用，加载扩展前拒绝与 `agentos_router`、`adx_router` 同时配置。独立 `http` 模式在装配时拒绝。
- `assembly.py` 的 `assemble_client` 调用同文件的 `resolve_agent_server_client` 选择客户端。显式 Runtime 缺少合法扩展时启动失败。内置 WebSocket 工厂仅在选择固定目标时执行，两个版本都使用 `StaticAgentClient`。
- 固定客户端按启动时的 `DeploymentProfile` 选择共享目录、进程恢复和预处理。个人版共享目录，有回调时可恢复本地进程，不查企业绑定。企业版不共享目录，不安装本地重启回调。
- 两个版本保留首连、TLS、心跳、就绪状态、按需重连、服务端推送和取消清理。扩展返回的客户端保留原对象和声明的能力。部署画像读取客户端声明的 `shared_directory_layout`，缺省为不共享。装配不按客户端类型覆盖该属性。

## 连接与编排

- `WebSocketConnection` 只承担传输职责，不继承客户端契约，不提供业务预处理钩子。排队写入前和取得写锁后均校验连接状态，避免在新连接上发送上一代尚未发出的请求。
- `StaticAgentClient` 与 Managed、Delegated 一样继承 `SouthboundAgentClient`，必须提供单次和流式两个原生发送方法。直接实现 `AgentServerClient` 的扩展不受该约束。
- `build_static_client` 按配置的 URI 创建一份不可变的 `ConnectionTarget`，由 `StaticRouter` 和 `StaticWebSocketTransport` 共用。`StaticAgentClient` 在连接和装配个人版恢复组件时读取只读属性 `StaticRouter.target`，不单独保存目标。`connect` 拒绝与配置不一致的 URL。
- `StaticRouter` 显式继承 `RoutePolicy[RouteRequest, RouteSelection]`。业务请求通过 `resolve` 取得固定目标，保留会话 ID，不查询控制面或创建实例。请求指定的来源目标与固定目标不一致时拒绝请求。单次发送和流式迭代均在 `resolve` 返回的异步上下文中完成。
- 固定目标传输复用同一连接对象。`ConnectionPool` 摘除条目后，取消断开或关闭的等待者不得打断本批释放；
  后续启动、获取连接、断开及关闭都必须等它结束。仍在排队的操作取消时不改变池状态。
  释放本身失败不自动重试，也不把旧错误转给下一次操作。仅约束池管理的操作，不改变
  [连接内部任务的退出规则](S_04_websocket-connection.md)。回归见[等待取消后漏关连接](../../bugfix/southbound/B_20261230_1201_southbound-pool-retirement.md)。

## 个人版进程恢复

- 启用恢复时，`static/recovery.py` 中的 `_PersonalRecovery` 观察实例状态。仅收到 `runtime_state=failed` 不触发重启。收到 `instance_state=terminal_failed` 时立即暂停新请求，每轮恢复最多调用一次重启回调。
- 重启回调失败后仍在后台尝试重连，不重复发起重启。已知旧实例 ID 时，须等不同 ID 的实例就绪才放行。恢复期间拒绝的请求不自动重放。
- `StaticAgentClient.disconnect` 先取消并等待恢复任务结束，再关闭传输。未安装回调时，`lifecycle_status()` 返回 `None`，仍支持普通断线重连。

## 发送

- 每条普通单次或流式请求经过一次 `gateway.southbound_dispatch`。扩展直接接管或拒绝时，默认路径不查包、不发包。
- 执行默认发送时，`StaticAgentClient._resolved_target` 在路由选定后、调用传输前对最终信封执行一次可选预处理。流式响应分片不重复预处理。预处理失败不得作为传输异常重发。
- 企业版以 `channel_context.routing` 中的机器人身份查询绑定，覆盖来报中的专家包，空绑定写入空列表。连接复用不缓存上次结果。业务扩展改写的普通参数不能取代路由身份。

覆盖入口见[实施记录](../../features/F_20261224_1000_enterprise-static-websocket.md)。
