---
id: F_20261225_1631_southbound-readability
title: 南向请求链路与客户端选择的可读性重构
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound, southbound/control, southbound/data, southbound/orchestration, southbound/orchestration/managed,
  southbound/orchestration/static, southbound/orchestration/delegated, extensions/adx, extensions/agentos,
  extensions_v2/handler_ops, runtime, message_handler, startup, extensions, extensions/runtime_management_extension,
  enterprise/user_plane_auth]
files:
  - agent_gateway/runtime/events.py
  - agent_gateway/southbound/client.py
  - agent_gateway/southbound/data/websocket.py
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_gateway_lazy_exports.py
  - agent_gateway/southbound/orchestration/mode.py
  - agent_gateway/southbound/orchestration/assembly.py
  - agent_gateway/startup/deployment_profile.py
  - agent_gateway/extensions/manager.py
  - agent_gateway/extensions/runtime_management_extension/extension.py
  - agent_gateway/enterprise/user_plane_auth/enabled.py
  - tests/unit_tests/gateway/test_cron_phase1_architecture.py
  - agent_gateway/southbound/orchestration/route_policy.py
  - agent_gateway/southbound/orchestration/static/client.py
  - agent_gateway/southbound/orchestration/static/router.py
  - agent_gateway/southbound/orchestration/static/recovery.py
  - agent_gateway/southbound/control/local.py
  - agent_gateway/southbound/control/interfaces.py
  - tests/unit_tests/gateway/test_southbound_contracts.py
  - tests/unit_tests/gateway/test_southbound_control.py
  - tests/unit_tests/gateway/test_agent_client_mode.py
  - tests/unit_tests/gateway/test_runtime_client_assembly.py
  - agent_gateway/southbound/orchestration/managed/client.py
  - agent_gateway/southbound/orchestration/managed/router.py
  - agent_gateway/extensions/agentos/agentos_router/router_client.py
  - agent_gateway/extensions/agentos/agentos_router/third_agent.py
  - agent_gateway/extensions/agentos/auth_revocation/instance_stop.py
  - agent_gateway/extensions_v2/handler_ops/gateway_ops.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/southbound/orchestration/client.py
  - tests/integration/gateway/test_link_tls_clients.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_static_southbound_client.py
  - agent_gateway/southbound/control/runtime.py
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
  - agent_gateway/southbound/orchestration/delegated/router.py
  - agent_gateway/southbound/orchestration/delegated/rpc_origins.py
  - tests/unit_tests/extensions/test_runtime_route_errors.py
  - tests/unit_tests/extensions/test_runtime_unary_resend_and_retry_budget.py
  - agent_gateway/southbound/orchestration/managed/channel_sync.py
  - tests/unit_tests/gateway/test_channel_sync.py
  - tests/unit_tests/extensions/test_agentos_router.py
  - agent_gateway/southbound/orchestration/delegated/client.py
  - agent_gateway/extensions/runtime_management_extension/runtime_routed_client.py
  - tests/unit_tests/extensions/test_runtime_extension_packaging.py
  - tests/unit_tests/extensions/test_runtime_identity_admission.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
  - tests/unit_tests/gateway/test_ag_ui_routing.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
  - tests/unit_tests/gateway/test_business_southbound_dispatch.py
  - tests/unit_tests/gateway/test_message_handler_cron_push.py
designs: []
design_note: 沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。
---

# 南向请求链路与客户端选择的可读性重构

## P09a　明确 Runtime 委托客户端的发送入口

2026-12-28。原 `DelegatedRouter` 实现了南向客户端的单次和流式发送。
将其迁至 `delegated/client.py` 并改名为 `DelegatedAgentClient`，保留原方法体。
扩展仍装配 `RuntimeRoutedAgentClient`，父类和模块属性转发指向新实现，构造注入保持不变。
旧客户端不设别名，给后续独立的 Pod 选址类留出 `DelegatedRouter` 名称。
反向 RPC 来源记录和选址仍在客户端，日志分类随模块路径迁移。

- 基于 `develop@c2828c7cf`，macOS、Python 3.11.18。迁移前后运行同一组 26 个测试文件，各 956 项通过。仅迁移已有引用，覆盖延迟加载、鉴权、重发、保活、反向 RPC 和回环 TLS。
- 独立安装 Gateway wheel，验证非 Runtime 模式延迟加载、Runtime 注册、构造注入、模块属性转发，以及屏蔽 Runtime 扩展时直接导入父类。
- 与 !1372 的 `bc11f6671` 和 !1374 的 `97bb8d7ed` 试合并，追加一体机和固定地址场景后共 1343 项通过。未跑全仓测试或连接真实企业 Runtime。

## P06　托管客户端的渠道同步

2026-12-28。单次与流式发送方法相邻，两处均在业务发包前调用 `ManagedChannelSync.ensure_current`。
客户端负责避免递归、准备信封、复用或获取连接和实际发包。同步组件管理快照、配置代次和每个沙箱的同步结果。
通用管理广播仍在客户端，渠道筛选与合并规则仍由应用装配注入。行为边界见[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

以 `develop@7d2f7fbed` 为基线，独立于 [!1369](https://gitcode.com/openJiuwen/agent-gateway/pull/1369) 的客户端改名。
使用 macOS、Python 3.11.18 和 `uv sync --frozen --extra test` 验证。

- 基线、本次提取和与 !1369 的试合并版本分别运行相同的 52 个文件，各 1380 项通过，覆盖渠道配置、托管请求、ADX、AgentOS、V2、回环网络、TLS 和定时任务投递。既有同步用例改用组件及真实的配置保存入口，未增加用例。
- 与 !1369 的 `da8463975` 双向试合并，结果树相同，发送逻辑落在 `managed/client.py`。用临时脚本在三个版本对照 14 个场景，含首发和复用、防递归、取消释放、退役、失败上限、广播增量及旧代回写。
- 独立安装候选 wheel，确认同步组件和 ADX、AgentOS 两个扩展入口可导入。未运行全仓测试或部署真实服务。

## P08　分离个人版进程恢复

2026-12-28。个人版和企业直连共用固定目标的发送流程，只有注入重启回调的个人版需要跟踪实例替换。
将 `_PersonalRecovery` 和握手状态解析一起放到 `static/recovery.py`，保留原有日志分类。
`static/client.py` 仍在发送前检查可用性，断开时先关闭恢复任务再关闭传输。
装配入口和两种部署的差异见[固定目标客户端规约](../specs/southbound/S_03_static-client.md)。

在 macOS、Python 3.11.18 上对比 `develop@c2828c7cf` 与本次拆分。

- 相同的 22 个测试文件各通过 827 项，覆盖装配、直连、握手失败、业务分发和 TLS。沿用已有用例。
- 仓外用本地 WebSocket 对比正常替换、重启回调抛错和恢复中关闭。重复故障只触发一次重启，恢复期的单次和流式请求都未发出。前两种场景仅在新连接上收到恢复后主动发送的两条请求，关闭后无残留恢复任务。
- 独立安装 wheel 后复验上述三种场景，并核对个人版有无回调和企业直连的装配结果。未运行全仓测试或真实 AgentServer 进程重启。

## P14a　固定直连共用装配时的目标

2026-12-29。个人版和企业直连都在装配时确定地址。此前连接和恢复调用 `get_target()`，
每次发送又通过 `resolve_target()` 取回同一个目标。`build_static_client` 现在直接把同一份
`ConnectionTarget` 交给 `StaticRouter` 和 `StaticWebSocketTransport`。客户端不再单独保存目标。
首连和个人版恢复没有业务信封，客户端从 `StaticRouter.target` 读取固定目标。发送仍走 `resolve`，
保留来源校验和会话 ID。传输层继续校验连接目标并标记推送来源。详见[直连规约](../specs/southbound/S_03_static-client.md)。

- 删除 `StaticControl` 和 `FixedTargetControl`。内部构造改用 `StaticAgentClient(StaticRouter(target), transport, ...)`。
  基线的 Delegated 仍使用 `TargetControl` 和 `ResolvedTarget`，本步保留这两个类型，独立于 P14 合入。
- 将固定目标的对象身份断言从控制面迁到路由器，保留来源不匹配时的拒绝用例。直连与控制面定向测试通过 34 项。
- macOS、Python 3.11.18。基线 `develop@69a7830fe`、本分支和与 [!1444](https://gitcode.com/openJiuwen/agent-gateway/pull/1444)
  的 `282e7ed58` 试合并版各通过同一组 78 个文件、2391 项测试。两个合入顺序得到相同文件树。
- 仓外对照上述三版和独立安装的本分支 wheel，URL 与来源校验、预处理、流式关闭和取消顺序一致。
  本地 WebSocket 回环验证个人版正常恢复、重启回调失败和恢复中关闭。未运行全仓测试或部署真实服务。

## R1　从固定直连提取选址协议

2026-12-29。原 `RoutePolicy` 依赖固定直连的请求和结果类型。将协议提到 `orchestration/route_policy.py`，
用两个类型参数约定一次发送尝试的输入和选址结果。`StaticAgentClient` 使用 `RoutePolicy[RouteRequest, RouteSelection]`。
请求和结果留在 `static/router.py`。`StaticRouter` 显式继承该协议，便于从类定义直接查看选址约定和类型参数。装配时仍只创建原有的路由器。
固定目标和来源校验见[直连规约](../specs/southbound/S_03_static-client.md)。本步不修改控制面或另外两个场景。

- macOS、Python 3.11.18，`develop@7c541de9b`、R1 和与 [!1393](https://gitcode.com/openJiuwen/agent-gateway/pull/1393) 的 `5a5e96e04` 试合并版各通过相同的 27 个文件、996 项测试，覆盖装配、来源校验、业务分发、企业直连预处理、TLS 和消息追踪。
- 仓外对比单次、完整流、提前关流、预处理失败、传输异常、取消时的预处理次数与退出顺序，并用本地 WebSocket 验证个人版恢复。独立安装 wheel 后复验一致，加载直连未引入 ADX 或 Runtime 扩展。未跑全仓或部署真实服务。
- 协议文件按类型名命名为 `route_policy.py`，各场景的 `router.py` 放具体实现。模块改名和显式继承两次调整后，本分支与 `develop@f9384dd1a` 试合并版均各通过上述 996 项测试。独立安装 wheel 后复验导入和 WebSocket 回环，Python 3.11 和 3.14 均确认直接父类及两个类型参数符合声明。

## P02　让数据面独立判断流式分片是否失败

[议题 #489](https://gitcode.com/openJiuwen/agent-gateway/issues/489) 的 P02 解决一个导入依赖。
原先 `WebSocketConnection` 为判断分片是否失败而导入 `southbound.client`，同时加载了客户端的业务分发代码。
将 `is_failed_agent_chunk` 原样移到 `runtime/events.py`，与 `TERMINAL_ERROR_EVENT_TYPES` 放在一起。
WebSocket 和 `MessageHandler` 直接使用同一实现。`southbound.client` 继续导出原函数和常量，
兼容 `common.client.agent_client` 别名。发送流程、错误事件集合和追踪时机保持不变。

2026-12-25 基于 `aa4f6677f`，在 Windows、Python 3.11 下验证。

- `test_gateway_lazy_exports.py` 在独立进程导入 `WebSocketConnection`。迁移前 `sys.modules` 包含 `agent_gateway.southbound.client`，迁移后不再包含。
- 本地对照 78 组输入，覆盖 `ok=False`、五类终态错误、旧式完成帧和普通分片。新旧结果一致，输入未被修改。
- 运行导入、传输追踪、消息处理、业务分发、固定直连、ADX 和 Runtime 路由相关的 13 个测试文件，467 项通过。未运行全仓测试或部署服务。

## P03　把客户端选择放回装配流程

2026-12-28 修订 [!1343](https://gitcode.com/openJiuwen/agent-gateway/pull/1343)。
早期方案把两个模块上移到南向根目录，仍需跨文件追踪选择和直连工厂。
P03 将两个模块保留在 `southbound/orchestration/`，当时计划后续一起移到 `clients/`。该计划在 P05a 前取消。

`mode.py` 负责模式读取、配置与扩展注册校验。`assembly.py` 的 `assemble_client` 是
`resolve_agent_server_client` 唯一的生产调用方，两个函数相邻。保留扩展优先级、显式 Runtime 失败和直连延迟构造。
`orchestration.mode` 和 `agent_client_mode` 显式导入旧函数时按需返回装配模块的同一函数，避免读取配置时引入装配依赖。
契约见[固定目标 WebSocket 客户端规约](../specs/southbound/S_03_static-client.md)。

基于 `0b236ac0f`，macOS、Python 3.11.18，使用 `uv sync --frozen --extra test` 安装依赖后验证。

- 18 个文件共 670 项定向单测通过，覆盖配置、注册、启动、延迟导入、固定直连、ADX 和 Runtime。
- `test_enterprise_static_network.py` 和 `test_link_tls_clients.py` 共 15 项本地集成测试通过。
- 独立目录安装 wheel，从四个入口分别导入，验证函数与异常身份、装配补丁及扩展路径不加载直连实现。未运行全仓测试或部署真实服务。

## P11 + P12　启动校验、装配和独立入口共用客户端选择规则

2026-12-29。[!1440](https://gitcode.com/openJiuwen/agent-gateway/pull/1440) 将 P11 和 P12 一起交付，避免扩展注册和装配分别解释环境变量。
`read_agent_client_mode()` 保留归一化字符串及未知值，供旧接口和漂移诊断使用。

- 启动校验、画像中的用户面判定和客户端装配读取 `profile.requested_mode`。首次访问时从该画像的 `client_mode` 派生，
  画像更新产生的新对象自行派生。构造参数不变，校验和选择函数的 `mode` 兼容枚举及原字符串。
- Runtime 注册、扩展加载失败处理、企业用户面鉴权使用 `read_requested_mode()`，仍在调用时读环境。
  企业版条件和可选扩展失败规则不变。SSH 仍按配置的扩展 ID 准入。装配后的业务能力判断留给 P13。
- macOS、Python 3.11.18。基线 `develop@13aec9980` 与本次改动各通过 43 个文件的 1600 项测试，
  叠加 !1439 的 `943782a98` 后同一组文件通过 1603 项。仅将 TLS 预检用例的画像替身换为真实画像，保留原断言。
- 仓外对照三版源码与独立安装的 wheel，覆盖 12 组环境输入、160 次配置校验、96 次客户端选择、4 组装配、
  24 组环境变化与 18 组扩展加载异常。比较错误信息、工厂和扩展调用次数、读取时机及旧入口兼容性。
  未运行全仓测试或部署真实服务。

## P05a　统一取实例和引用交接，分离 ADX 准备

2026-12-28。#489 已取消 P04 目录迁移，取代 P03 中迁入 `clients/` 的计划。保留 `southbound/client.py` 与 `orchestration/`。
删除只转发到 `assembly` 的 `orchestration/client.py`。4 个测试文件的 9 处导入分别指向装配模块和公共客户端模块。保留其他兼容入口和原有断言。

`ManagedRouter._resolve_agent` 依次取实例、执行平台准备、向调用方交接活动引用。ADX 只实现取实例错误映射和按需配置网络，不再覆写整个流程。
网络错误在准备阶段分类，时间戳在释放前记录。释放异常改由托管路由日志记录，保留原始错误。详见[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

以 `6f4539aaa` 为基线，macOS、Python 3.11.18，使用 `uv sync --frozen --extra test`。

- 修改前后各运行 27 个文件的定向单测和本地集成测试，均为 873 项通过。覆盖 ADX、AgentOS 路由与 SSH、渠道同步、业务分发、客户端装配、WebSocket 回环和 TLS。
- 临时对照 10 组取实例和准备分支，检查 WebSocket 就绪上下文、错误链、释放条件和实例 ID。使用模拟 ADX 后端及连接复验新建和复用，单次及流式准备失败均未发送业务报文，恢复后复用原实例，活动引用数归零。
- 独立安装 wheel 验证旧装配别名消失、延迟加载和 JiuwenSwarm 使用的两个入口仍可用。未运行全仓测试或部署真实服务。

## P05b　将托管客户端移到 managed/client.py

2026-12-28。P05a 中的 `ManagedRouter` 本身是 `SouthboundAgentClient` 的子类，承担单次和流式请求。
将它改名为 `ManagedAgentClient`，从 `orchestration/managed/router.py` 移至同目录的 `client.py`。
这一步只调整内部类名、导入、补丁及类型判断，保留取实例、渠道同步、发送和释放的实现。选址职责尚未拆出。

`AdxRouterClient` 和 `AgentOSRouterClient` 保留扩展入口。AgentOS 的旧模块与新实现共享模块对象，
使现有工作区补丁仍作用于请求执行时读取的变量。旧内部类与模块不设别名，直接导入者需迁移。
V2 实例查询按新基类识别托管客户端。详见[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

以 [!1365](https://gitcode.com/openJiuwen/agent-gateway/pull/1365) 的 `daea47914` 为基线，使用 macOS、Python 3.11.18 和 `uv sync --frozen --extra test`。

- 迁移前后各运行相同的 54 个文件，各 1385 项通过。覆盖 ADX、AgentOS、鉴权、装配、业务分发、V2 查询、渠道、WebSocket 回环、TLS 和定时任务投递。保留已有断言，未新增测试。
- 独立安装候选 wheel，分别先导入 AgentOS 包级客户端、新实现和 ADX 扩展，验证延迟加载、继承与模块身份、工作区补丁和旧内部路径移除。
- 从 JiuwenSwarm `008f2b9412` 单独取出 `test_agentos_file_transfer.py` 与 `test_agentos_file_api_iam.py`，使用候选 wheel 运行，49 项通过。未改下游依赖，未运行全仓测试或部署真实服务。

## P06a　把实例选择从托管客户端拆出

2026-12-28。P05b 释放的 `managed/router.py` 现在定义独立的 `ManagedRouter`。它只持有客户端已有的
`AgentManager`，没有发送接口或连接池。普通请求和 SSH 允许创建，中断和清理只查就绪实例。
两条路径共用 `InstanceRequest` 解析用户、实例类型和会话。客户端在取实例前需要实例类型来决定是否追踪
WebSocket 就绪，因此普通路径先解析再调用 `resolve_or_create`。创建回调按次传入，保留扩展覆写和调用时替换的效果。

`ManagedAgentClient` 保留准备、错误映射、发送和引用交接。文件、预热和 Web 端点沿用各自的获取流程。
见[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

清理请求与中断统一向 `get_agent` 传入会话 ID。此前清理路径在没有会话值或未启用会话键时传入 `key_values=None`。
`AgentManager` 仅按配置的字段生成实例键，因此未启用时忽略会话，启用且缺值时仍报错。客户端保留三类请求各自的错误处理。

基于 `develop@87b048bbd`，使用 macOS、Python 3.11.18 验证。

- 基线、P06a、与 [!1370](https://gitcode.com/openJiuwen/agent-gateway/pull/1370) 的 `8aa494d52` 试合并版本分别运行相同的 64 个测试文件，各 1804 项通过。两种合入顺序得到相同文件树。
- 仓外对照 34 个场景，实例选择、响应或异常、准备、发包和按代次释放行为一致。对照 96 组字段顺序、会话和实例类型，所得实例键或参数错误一致。
- 本地 WSS 和 OTel SDK 验证单次、流式、实例复用、首次同步和广播的追踪上下文。独立安装 wheel，验证四种导入顺序、扩展入口和选址类边界。未跑全仓或部署真实一体机。

## R2　流式请求由 ManagedRouter 持有实例引用

2026-12-29。以往准备失败时由 `_resolve_agent` 释放实例，准备成功后改由流式发送端释放。
现在 `ManagedRouter` 显式继承 `RoutePolicy[ManagedRouteRequest, AgentRuntime]`。一次 `resolve` 取得一次引用，
退出时按实例键和 `expected_agent_id` 归还。创建回调仍在请求时传入，取实例与准备工作仍在请求任务内执行。

客户端用 `AsyncExitStack.enter_async_context` 进入选址上下文。取到实例即恢复就绪追踪上下文，
实例引用持续到响应流关闭。准备失败时提前关闭选址上下文，避免在错误分片交给调用方后继续占用实例。
单次请求与 SSH 复用取实例时的追踪、异常映射和准备失败保护，仍由原调用方在成功后释放。
见[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

- macOS、Python 3.11.18。基线 `develop@f9384dd1a`、R2 及与 [!1425](https://gitcode.com/openJiuwen/agent-gateway/pull/1425) 的 `f4f90cf52` 试合并版分别运行相同的 54 个测试文件，各 1836 项通过。
- 仓外对照上述三版和独立安装的 wheel。34 组已有场景与 19 组流式场景结果一致，覆盖并发复用、按代次释放、提前关闭、准备时二次取消、释放失败与业务异常透传。
- 本地 WSS 回环首次创建、再次复用，共一次握手、两次业务发包，每次三个分片。OpenTelemetry 记录的父子关系和报文追踪上下文一致。未跑全仓或部署真实一体机。

## R3　普通单次请求复用流式选址和引用释放

2026-12-29。普通单次请求原来与中断、清理共用一个 `finally`。接入 R2 后，如果继续无条件释放，
一个普通请求就会归还两次引用，可能误减同一实例上另一个请求的计数。

R2 在客户端用 `AsyncExitStack` 分开就绪追踪和实例引用的有效期。R3 将取实例时的追踪和错误转换移入
`ManagedRouter._select_instance`。普通单次和流式入口都直接使用 `async with self._instance_router.resolve(request) as runtime`。
Router 先恢复追踪上下文，再调用客户端提供的准备钩子。准备失败时，Router 在交出实例前保护引用释放。
仅进入时的已知错误转成 `ManagedRouteEntryError`，避免把发送或退出时的同类异常误报为选址失败。

`_send_existing` 单独处理只查就绪实例的中断与清理，命中后与普通单次请求共用 `_send_to_runtime`。
SSH 中继复用选址和准备，成功后的引用仍由会话持有。每个普通请求绑定一次平台钩子，无新增远端调用或逐片选址。
见[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

- macOS、Python 3.11.18，基线 `develop@cbbb61efe` 与候选运行同一组 54 个测试文件，各 1847 项通过。测试文件只更新一处过时的入口说明，断言不变。
- 基线、候选和独立安装的 wheel 在仓外对照 47 组单次、34 组既有及 19 组流式场景。结果一致，覆盖并发复用、实例替换、准备失败、二次取消、只查就绪实例及缺参分支。另验证准备时抛出含取消的异常组，引用释放一次，原异常组透传。
- 本地 WSS 回环分别验证单次、流式和项目列表的首次创建与再次复用。每组一次握手、两次业务发包，结束后活动计数归零。OpenTelemetry 父子关系和报文采样标记与基线一致。未跑全仓或部署本次候选到真实一体机。

## P10　提取委托客户端的反向 RPC 来源表

2026-12-28。反向 RPC 的工具应答要回到发起调用的 Pod，即使会话路由已经改变。
将登记、回滚、应答匹配和淘汰集中到 `delegated/rpc_origins.py` 的 `RpcOriginTable`。
每个委托客户端持有一张表，仍由客户端解析推送、执行鉴权和 HTTP 发送。P10a 拆出选址时复用这张表。

- 推送在调用处理器前按 `(session_id, jsonrpc_id)` 登记。失败或取消只撤销本次登记，同键的新记录不受影响。
- 鉴权后先取出精确匹配的记录。过期命中直接拒绝，未命中时仅允许一方缺少会话且 RPC ID 唯一的兼容匹配。
  发送前消费来源，失败不改投。保留 30 分钟有效期和 8192 条上限。广播只读有效来源，断连清空。
- 在 macOS、Python 3.11.18 上，`develop@bedd325e4`、P10 和与 [!1386](https://gitcode.com/openJiuwen/agent-gateway/pull/1386) 的 `2e7a7f36f` 合并版各运行 32 个测试文件，均为 1095 项通过。双向试合并结果相同，改动随改名落在 `delegated/client.py`。
- 仓外用两个回环 HTTP 服务模拟不同 Pod。三版对照同键覆盖后取消、跨会话同 ID、过期、鉴权和 HTTP 失败等场景，收到的 12 次请求一致，均未重新查询路由。分别独立安装 P10 和合并版的 wheel 复验通过。未跑全仓或连接真实企业 Runtime。

## P10a　拆出委托场景的 Pod 选址

2026-12-28。P09a 迁走原客户端后，`delegated/router.py` 中的 `DelegatedRouter` 只负责选址。
每个 `DelegatedAgentClient` 创建一个路由器，复用现有 Runtime 连接和 P10 的 `RpcOriginTable`。
扩展仍装配 `RuntimeRoutedAgentClient`，客户端保留鉴权、业务重发判断、保活、改绑和清理。

- `resolve` 只重试 Runtime 查询，同一轮共用请求 ID 和截止时间。免路由管理请求仍直接取配置地址。
- `resolve_reply` 在客户端鉴权后消费一次来源，工具应答不改投。中断前客户端先记录本会话的推流地址，
  再等待连接池返回端点。`interrupt_targets` 按最近推流、当前路由、其他已连接端点的顺序去重。
  客户端依次尝试，确认停止即结束。拆分没有增加网络请求或逐分片选址。
- macOS、Python 3.11.18，`develop@81ebaeed6` 与拆分版运行相同的 42 个测试文件，各 1311 项通过。
  独立安装 wheel 验证延迟加载、扩展注册、共享来源表和独立导入。
- 仓外对照基线、源码和 wheel。HTTP/SSE 回环中三版各有 10 次查询、11 次业务请求、8 次保活和 1 次改绑，
  顺序一致。11 组反向 RPC 场景各版均收到 12 次 HTTP 请求，未查路由。另对照 20 组超时、取消、
  推流中断和资源清理等场景，结果一致。未跑全仓、压力测试或连接真实企业 Runtime。

2026-12-29 检视后，路由模块通过 `default_http_base()` 读取可选地址。单次和流式免路由请求
在发送前直接检查地址，广播仍可跳过缺失的默认地址。原先直接调用校验函数的用例改从
`send_request` 进入，保留原有错误码和配置提示断言。重跑上述 1311 项均通过。
源码和独立安装的 wheel 复验中，5 种免路由方法在缺地址时均未发出单次或流式请求，
广播仍能列出已有连接。两种异常经扩展入口导入时仍指向原来的类。

## R4　企业版普通单次请求按发送尝试选址

2026-12-29。P10a 的 Runtime 查询移到 `DelegatedRouter.lookup`，同一轮查询重试共用不可变的
`TargetRequest` 和截止时间。`DelegatedRouter` 显式继承 `RoutePolicy`，`resolve` 在查询结束后
交出 Pod 地址和路由 ID。Runtime 管理 Pod，退出时无需释放本地实例，也不自动续租。

- `DelegatedAgentClient._send_routed_unary` 每次发送单独进入 `resolve`。只有首次 HTTP 发送失败才判断
  能否重发。重发沿用业务信封，只更换路由请求 ID。收到响应后仅续租最后一条路由，再按需改绑。
  两次尝试各自退出，第二次失败仍抛出该次异常，首次错误保留在警告日志中，不再隐式串入第二次异常链。
- 中断、保活恢复和流式请求直接调用 `lookup`。工具应答只回来源 Pod。流式发送接入 `resolve` 留给 R5。
- macOS、Python 3.11.18。基线 `cbbb61efe`、R4 和叠加 [!1435](https://gitcode.com/openJiuwen/agent-gateway/pull/1435)
  的 `65e78935f` 各运行相同的 78 个测试文件，均为 2387 项通过。跟进 `develop@aed8d7f72` 后复跑 427 项通过。
  原有测试只适配调用与替身，断言不变。
- 仓外 HTTP/SSE 回环对照以上版本和独立安装的 wheel。各有 12 次路由查询、13 次业务请求、9 次续租和
  2 次改绑，顺序一致。11 组反向 RPC 场景均未查询 Runtime。另对照 11 组单次发送与 20 组异常及清理场景。
  未跑全仓或连接真实企业 Runtime。

## R5　企业版流式请求按发送尝试选址

2026-12-29。延续 R4，`DelegatedAgentClient._send_request_stream_native` 将首次发送和一次可选重发
合到同一个循环。每轮进入 `DelegatedRouter.resolve` 一次，选出的 Pod 和路由 ID 用于本轮完整的流迭代。
中断和亲和恢复继续直接调用 `lookup`。Runtime 的查询预算不覆盖业务流。

- 只有首次选址失败或取消才在选址阶段标记 AG-UI 请求尚未派发。鉴权取消沿用原路径。
  首次尝试尚未交付分片且允许安全重发时，先清除旧流的取消标记，再换路由请求 ID。业务 ID 保持不变。
  若重试也失败，首次错误仍有警告日志，不再隐式串入第二次异常链。
- 只在成功进入 `resolve` 后更新路由 ID。重选失败仍给首条路由做收尾续租，重选成功只给新路由做收尾续租。
  同会话共享的周期保活和团队后台任务的额外引用沿用 `_stream_with_touch` 的管理方式。
- macOS、Python 3.11.18。[!1438](https://gitcode.com/openJiuwen/agent-gateway/pull/1438) 基线 `651120bc7`、
  R5、`develop@dfc4d6d76` 叠加 [!1435](https://gitcode.com/openJiuwen/agent-gateway/pull/1435) 与 R4、R5 的版本
  各跑相同的 78 个测试文件，均为 2387 项通过，覆盖固定直连、托管和委托场景。R5 首次提交未改测试。
- 仓外对照三版和独立安装的 wheel。19 组流式场景核对分片、派发标记、取消、重发、续租、共享保活和
  OpenTelemetry 上下文。HTTP/SSE 回环每版 12 次查询、13 次业务请求、9 次续租和 2 次改绑，时序一致。
  另对照 !1435 和合并版的托管 WSS 创建与复用，实例引用均归零，追踪关系一致。未跑全仓或连接真实企业 Runtime。
- [!1439](https://gitcode.com/openJiuwen/agent-gateway/pull/1439) 检视后补充 3 个流式用例。保留真实 Router 和
  HTTP/SSE 处理，模拟 Runtime 与 Pod，验证重选前清理取消标记、重选成功只续租新路由、失败仍续租原路由，
  以及交付分片后断流不重发。单次和流式均检查重发更换路由请求 ID、保留业务请求 ID。
- 同一组 6 个相关测试文件在 R4 和 R5 各通过 177 项。临时副本中分别引入 11 种错误，均触发对应测试失败，
  其中反转未派发判断触发 7 项既有 AG-UI 用例失败。补测后在 R5 复跑上述 78 个文件，2390 项通过。

## P14　委托路由器直接调用 Runtime 的 route 方法

2026-12-29。R4、R5 已将 Pod 查询策略集中在 `DelegatedRouter.lookup`。按
[#489](https://gitcode.com/openJiuwen/agent-gateway/issues/489) 的方案，装配时只给 Router 传入
`RuntimeSessionRouteClient.route` 绑定方法。普通请求走 `resolve → lookup → route`，中断和亲和恢复
仍可直接调用 `lookup`。客户端用 `_control` 保存控制面对象，传给 Router 的是 `_control.route`。
客户端继续负责续租、改绑，断开时只关闭自己创建的控制面客户端。构造参数 `route_client` 保持不变。

- 移除内部适配器 `RuntimeTargetControl`，固定直连仍使用 `TargetControl`。Runtime 仍返回 `RouteResult`。
  `lookup` 对每个成功结果调用 `control/runtime.py` 中的 `connection_target_from_route`，
  让注入的查询结果也经过 URL 校验和基址转换，保留 Pod ID 与 mTLS 绑定。查询预算、重试和路由 ID 回退不变。
- 构造后重新赋值 `route_client.route` 不会更换已绑定的回调。两个预算测试在创建客户端前设置替身。
  原适配器用例改从实际 Router 检查传参和选址结果，并核对转换后的连接身份。
- macOS、Python 3.11.18。基线 `develop@69a7830fe` 和本次改动各运行 78 个文件，均通过 2391 项。
  仓外对照两版源码及独立安装的 wheel，19 组流式场景和 HTTP/SSE 回环事件顺序一致，
  每版 12 次查询、13 次业务请求、9 次续租、2 次改绑。未跑全仓测试或连接真实企业 Runtime。
