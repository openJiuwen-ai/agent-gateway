---
id: F_20261225_1631_southbound-readability
title: 南向请求链路与客户端选择的可读性重构
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound, southbound/data, southbound/orchestration, southbound/orchestration/managed, southbound/orchestration/static, extensions/adx, extensions/agentos, extensions_v2/handler_ops, runtime, message_handler]
files:
  - agent_gateway/runtime/events.py
  - agent_gateway/southbound/client.py
  - agent_gateway/southbound/data/websocket.py
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_gateway_lazy_exports.py
  - agent_gateway/southbound/orchestration/mode.py
  - agent_gateway/southbound/orchestration/assembly.py
  - agent_gateway/southbound/orchestration/static/client.py
  - agent_gateway/southbound/orchestration/static/recovery.py
  - tests/unit_tests/gateway/test_agent_client_mode.py
  - tests/unit_tests/gateway/test_runtime_client_assembly.py
  - agent_gateway/southbound/orchestration/managed/client.py
  - agent_gateway/extensions/agentos/agentos_router/router_client.py
  - agent_gateway/extensions/agentos/agentos_router/third_agent.py
  - agent_gateway/extensions/agentos/auth_revocation/instance_stop.py
  - agent_gateway/extensions_v2/handler_ops/gateway_ops.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/southbound/orchestration/client.py
  - tests/integration/gateway/test_link_tls_clients.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_static_southbound_client.py
  - agent_gateway/southbound/orchestration/managed/channel_sync.py
  - tests/unit_tests/gateway/test_channel_sync.py
designs: []
design_note: 沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。
---

# 南向请求链路与客户端选择的可读性重构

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
