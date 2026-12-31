---
id: S_02_adx-managed-client
title: 一体机 ADX 托管客户端规约
type: S
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [extensions/adx, extensions/agentos, southbound/orchestration, southbound/orchestration/managed, southbound/data, extensions_v2/handler_ops]
files:
  - agent_gateway/application/channel_mount.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/extensions/agentos/agentos_router/agentos_authenticator.py
  - agent_gateway/extensions/agentos/agentos_router/extension.py
  - agent_gateway/extensions/agentos/agentos_router/router_client.py
  - agent_gateway/southbound/orchestration/route_policy.py
  - agent_gateway/southbound/orchestration/managed/client.py
  - agent_gateway/southbound/data/managed_websocket.py
  - agent_gateway/southbound/orchestration/managed/router.py
  - agent_gateway/extensions_v2/handler_ops/gateway_ops.py
  - agent_gateway/southbound/orchestration/managed/channel_sync.py
---

# 一体机 ADX 托管客户端规约

修订于 2026-12-31。适用于 `agentos_router` 扩展装配的 ADX 客户端。见[客户端合并](../../features/F_20261221_1037_adx-managed-client.md)、[托管连接解耦](../../features/F_20261223_1552_adx-websocket-connection.md)、[渠道边界设计](../../designs/active/D-20261225-1045-managed-router-channel-boundary/design.md)和[IAM 资源释放](../../features/F_20261230_1242_agentos-iam-transport-close.md)。

## 装配与职责

- `AgentOSRouter.get_client()` 返回 `AdxRouterClient`，模式标识为 `adx_router`。它继承 `AdxFileMixin` 和 `ManagedAgentClient`。后者在 `orchestration/managed/client.py` 中直接继承 `SouthboundAgentClient`。每个客户端只有一份实例管理器、连接池和生命周期状态。
- `extensions.agentos.agentos_router.router_client` 与 `southbound.orchestration.managed.client` 指向同一模块，保留包级 `AgentOSRouterClient` 的按需导出及构造适配。`managed.router.ManagedRouter` 负责选址及普通单次与流式请求的实例引用，不提供旧客户端接口。
- `ManagedAgentClient` 管理实例、连接与请求编排。`AdxControl` 将托管控制操作适配到 `AdxControlClient`。ADX 客户端负责工作区校验、沙箱命名、内置实例网络更新和入口 TLS，`AdxFileMixin` 提供文件操作。
- `ManagedWebSocketPool` 按沙箱复用 `WebSocketConnection`。默认连接只承担数据面职责，不继承 `SouthboundAgentClient`。ADX 创建连接时提供入口 TLS 上下文和握手追踪函数。
- 池内建连尝试在首次握手、每次退避后重试和发布连接前均须有效。托管客户端校验运行实例是否仍为当前代，连接池在异步校验前后核对尝试身份。关闭单实例、清空池或同名替换后，旧尝试不得再发起握手；已在途的握手仍须通过发布校验。见[实施记录](../../features/F_20261230_1300_managed-ws-retry-guard.md)和[退役回归](../../bugfix/southbound/B_20261230_1300_managed-ws-retry-guard.md)。
- 装配时选择可选的出站预处理函数。`ManagedAgentClient` 在单次、流式、初次渠道配置同步和配置广播时按信封调用。企业版按当前机器人的绑定覆盖专家包，无绑定时写空列表。连接预热和本地健康检查不触发预处理。

## 渠道运行时绑定

- Web/TUI 注册完成后，应用装配层通过 `application/channel_mount.py` 中的 `bind_channel_runtime()` 为客户端安装交互通道握手认证，并绑定渠道订阅与快照函数。
- `ManagedAgentClient` 仅从 `channel_manager` 导入 `base.ChannelType`，沿用 Web/TUI 连接预热规则，不直接导入渠道管理器或 Web 快照函数。
- `ManagedAgentClient.bind_channel_runtime()` 只接收事件订阅函数和渠道快照的选择/合并函数，不引入额外策略类型或模块。快照选择与合并规则仍由渠道模块维护，托管客户端只负责按注入函数发送、失败计数、配置代次和 sandbox 标记。
- ADX 通过独立的 `attach_web_channel()` 挂载容器文件能力，不再覆盖渠道管理器 setter。
- 只实现旧 `set_channel_manager()` 的扩展客户端继续由应用装配层回退调用；同时实现新旧能力的客户端只走新入口，避免重复订阅。

## 托管实例的渠道同步

- 每个客户端持有一个 `ManagedChannelSync`。客户端保留配置副本、事件订阅、信封预处理和连接获取，组件使用应用层传入的筛选与合并函数。未绑定规则时跳过首次下发，配置广播返回 `False`。
- 单次和流式业务发送前，`ensure_current` 复用当前连接向未同步的内置沙箱发送完整快照。同步请求本身跳过此步。首次同步连续失败三次后暂停尝试，普通同步失败不拦截业务请求，取消继续向上传递。
- `sync_channel_config` 仅向就绪的内置实例并发发送筛选后的变更。所有目标成功或无目标时保存合并后的完整快照。部分失败时保留上一份快照并撤销失败目标的同步标记。同步成功清除该沙箱的失败次数。
- 每次保存非空全局配置时递增代次，重置快照、同步标记和失败次数。在途旧代结果不能写回新代状态。沙箱退役时只清理对应实例的标记和计数。

## 请求与资源边界

- 启用 IAM 时，`AgentOSAuthenticator` 持有校验和刷新共用的 HTTP 客户端。普通 `disconnect` 不关闭认证器；最终 `shutdown` 通过可选的 `aclose` 释放它，首次连接前也适用。关闭不等同于禁用鉴权：有效格式的非空令牌校验返回 `IAM_UNAVAILABLE`，刷新返回 `None`，退避结束后不再发起请求。见[故障记录](../../bugfix/agentos/B_20261230_1242_agentos-iam-transport-close.md)。
- [Web 端点解析](../../features/F_20261231_0417_web-endpoint-hold.md)使用 `acquire=True` 取得的活动引用，只有在返回有效 URL 后才交给调用方。此时 `return_hold=True` 由调用方使用随结果返回的代次回调释放一次，否则沿用 `release_web_endpoint`。若未交付端点（包括空结果、异常或取消），客户端按实例键和 `expected_agent_id` 归还本次引用，不扣减同键新实例的计数；未申请引用时不释放。
- 普通单次和流式请求各进入一次 `gateway.southbound_dispatch`。ADX 单次健康检查在客户端本地响应，关闭状态返回 `ADX_ROUTER_CLOSED` 错误。健康检查不进入业务分发，不激活用户实例。
- `ManagedAgentClient` 持有的 `ManagedRouter` 与客户端共享同一 `AgentManager`。允许创建实例的请求保留创建回调、会话键和追踪标识。信封中的实例类型优先取 `params`，缺省时取 `channel_context`，沿用 `AgentRuntime` 的归一规则。
- `ManagedRouter` 显式继承 `RoutePolicy[ManagedRouteRequest, AgentRuntime]`。普通单次和流式入口直接使用 `async with self._instance_router.resolve(request) as runtime`。Router 以 `acquire=True` 取得实例，准备成功后交给客户端。单次响应返回、流结束、提前关闭、出错或取消时，Router 按实例键和 `expected_agent_id` 归还一次引用，同键新实例不受影响。
- `ManagedRouter._select_instance` 仅在获取实例时设置 WebSocket 就绪追踪上下文，恢复上下文后再调用客户端提供的 `_prepare_runtime`。默认不做额外准备。ADX 仅在内置实例配置了 `network` 时检查网络。
- 取实例阶段，ADX 仅将透出的 `AdxControlError` 转为 `AgentCreateFailed`。网络准备阶段的 `AdxControlError` 由 ADX 映射为 `NETWORK_UPDATE_FAILED`，阶段为 `network_update`。两者均保留原始异常链。普通请求仅将进入 `resolve` 时的 `ValueError`、`AgentCreatingTimeout`、`AgentCreateFailed` 包装为内部 `ManagedRouteEntryError`，供客户端返回原路由错误响应或分片。发送和正常退出不经过这层错误转换。
- 获取失败时不释放。准备失败或被取消时，Router 保护已取得引用的释放操作，先释放再返回准备错误，释放异常不覆盖原准备错误。SSH 中继通过 `_resolve_agent` 调用 `resolve_or_create`，透传 `trace_id`，在中继会话结束时释放引用。关闭未连接过的客户端也要释放 ADX 控制端 HTTP 资源。
- 中断和仅清理请求通过 `_send_existing` 调用 `resolve_existing`，不创建或准备实例。仅命中 READY 实例时，客户端才在发送结束后按 `expected_agent_id` 释放一次引用。未找到或尚未就绪时，客户端直接返回相应的成功结果。缺必需键时，中断透传 `ValueError`，Web 关闭通知仍成功，定时任务会话删除返回路由错误以便调度器重试。
- V2 的 `ops.targets()` 按当前已验证用户读取本进程中已有且带实例 ID 的记录，逐条核对归属。仅声明身份或匿名访问被拒绝。每条结果仅暴露 `instance_id`、`agent_type`、`status`，跨用户筛选返回空页。查询不创建实例、不触发连接。

## 断开与最终关停

- `ManagedAgentClient` 开始断开时撤销就绪。关闭标记不代表完成；并发 `disconnect()` 等待同一轮断开，完成后重复断开为空操作。取消等待者不取消已登记的清理。
- 首次连接和重新连接在控制端返回前也受断开约束。断开退役本轮全部在途连接；迟到的返回不得覆盖下一轮的就绪或计数。
- `AgentOSRouter.shutdown()` 委托给客户端。最终 `shutdown()` 等待正在进行的断开，再在 `finally` 调用可选的认证器关闭方法和 ADX 控制端兜底清理。即使未连接也执行最终清理。重复关停共享结果或异常；清理任务不等待自己。
- `connect()` 在断开进行中和最终关停开始后抛出 `RuntimeError`，跨过清理操作的连接返回也不能恢复就绪。普通断开完成后保留连接入口，不保证具体控制端的 HTTP 资源可重新打开。见[实施记录](../../features/F_20261230_1252_managed-client-shutdown.md)与[取消回归](../../bugfix/southbound/B_20261230_1252_managed-client-shutdown.md)。

## 验证入口

- IAM 生命周期与双向 TLS 见 `tests/unit_tests/gateway/test_adx_gateway_identity.py` 和 `tests/integration/gateway/test_link_tls_clients.py`。
- 尝试替换、退役与冷启动重试见 `tests/unit_tests/gateway/test_managed_websocket_pool.py`、`tests/unit_tests/extensions/test_agentos_router.py`。
- 装配、文件挂载与健康检查见 `tests/unit_tests/extensions/test_adx_router.py`、`test_adx_control_files.py`。
- 断开和关停交错、取消等待及重连见 `tests/unit_tests/extensions/` 下的 `test_adx_router.py`、`test_adx_router_network.py`、`test_agentos_router.py`。
- 连接复用、推送、断线、预处理和渠道同步见 `tests/unit_tests/extensions/test_adx_router_network.py`、`test_agentos_router.py` 和 `tests/unit_tests/gateway/test_channel_sync.py`。
- 分发与资源查询见 `tests/unit_tests/gateway/test_business_southbound_dispatch.py`、`extensions_v2/test_resource_queries.py`。
- SSH 与网络异常释放见 `tests/unit_tests/extensions/test_adx_ssh_relay.py`、`test_adx_live_network_policy.py`。
