---
id: S_02_adx-managed-client
title: 一体机 ADX 托管客户端规约
type: S
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [extensions/adx, southbound/orchestration/managed, extensions_v2/handler_ops]
files: [agent_gateway/extensions/adx/router_client.py, agent_gateway/southbound/orchestration/managed/router.py, agent_gateway/extensions_v2/handler_ops/gateway_ops.py]
---

# 一体机 ADX 托管客户端规约

修订于 2026-12-23。适用于 `agentos_router` 扩展装配的 ADX 客户端。见[客户端合并](../../features/F_20261221_1037_adx-managed-client.md)和[托管连接解耦](../../features/F_20261223_1552_adx-websocket-connection.md)。

## 装配与职责

- `AgentOSRouter.get_client()` 返回的 `AdxRouterClient` 本身就是 `ManagedRouter`，模式标识为 `adx_router`。由 `ManagedRouter` 直接继承 `SouthboundAgentClient`。每个客户端只有一份实例管理器、连接池和生命周期状态。
- `ManagedRouter` 管理实例、连接与请求编排。`AdxControl` 将托管控制操作适配到 `AdxControlClient`。ADX 客户端负责工作区校验、沙箱命名、内置实例网络更新、入口 TLS 和通道绑定，`AdxFileMixin` 提供文件操作。
- `ManagedWebSocketPool` 按沙箱复用 `WebSocketConnection`。默认连接只承担数据面职责，不继承 `SouthboundAgentClient`。ADX 创建连接时提供入口 TLS 上下文和握手追踪函数。
- 装配时选择可选的出站预处理函数。`ManagedRouter` 在单次、流式、初次渠道配置同步和配置广播时按信封调用。企业版按当前机器人的绑定覆盖专家包，无绑定时写空列表。连接预热和本地健康检查不触发预处理。

## 请求与资源边界

- 普通单次和流式请求各进入一次 `gateway.southbound_dispatch`。ADX 单次健康检查在客户端本地响应，关闭状态返回 `ADX_ROUTER_CLOSED` 错误。健康检查不进入业务分发，不激活用户实例。
- SSH 中继解析实例时透传 `trace_id`，中继期间持有实例活动引用，结束时释放。内置实例网络更新失败或取消时，释放本次已取得的引用。关闭未连接过的客户端也要释放 ADX 控制端 HTTP 资源。
- V2 的 `ops.targets()` 按当前已验证用户读取本进程中已有且带实例 ID 的记录，逐条核对归属。仅声明身份或匿名访问被拒绝。每条结果仅暴露 `instance_id`、`agent_type`、`status`，跨用户筛选返回空页。查询不创建实例、不触发连接。

## 验证入口

- 装配、文件挂载与健康检查见 `tests/unit_tests/extensions/test_adx_router.py`、`test_adx_control_files.py`。
- 连接复用、推送、断线、预处理和渠道同步见 `tests/unit_tests/extensions/test_adx_router_network.py`、`test_agentos_router.py` 和 `tests/unit_tests/gateway/test_channel_sync.py`。
- 分发与资源查询见 `tests/unit_tests/gateway/test_business_southbound_dispatch.py`、`extensions_v2/test_resource_queries.py`。
- SSH 与网络异常释放见 `tests/unit_tests/extensions/test_adx_ssh_relay.py`、`test_adx_live_network_policy.py`。
