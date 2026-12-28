---
id: F_20261225_1631_southbound-readability
title: 南向请求链路与客户端选择的可读性重构
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound, southbound/clients, southbound/data, southbound/orchestration, runtime, message_handler]
files:
  - agent_gateway/runtime/events.py
  - agent_gateway/southbound/client.py
  - agent_gateway/southbound/data/websocket.py
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_gateway_lazy_exports.py
  - agent_gateway/southbound/orchestration/mode.py
  - agent_gateway/southbound/orchestration/assembly.py
  - tests/unit_tests/gateway/test_agent_client_mode.py
  - tests/unit_tests/gateway/test_runtime_client_assembly.py
  - agent_gateway/southbound/clients/__init__.py
  - agent_gateway/southbound/clients/base.py
  - agent_gateway/southbound/clients/mode.py
  - agent_gateway/southbound/clients/assembly.py
  - agent_gateway/southbound/clients/static/client.py
  - agent_gateway/southbound/clients/static/router.py
  - agent_gateway/southbound/clients/managed/agent_manager.py
  - agent_gateway/southbound/clients/managed/router.py
  - agent_gateway/southbound/clients/delegated/router.py
  - agent_gateway/extensions/agentos/agentos_router/router_client.py
  - agent_gateway/extensions/agentos/agentos_router/agent_manager.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/extensions/runtime_management_extension/runtime_routed_client.py
  - agent_gateway/agent_client_mode.py
  - agent_gateway/common/client/agent_client.py
  - agent_gateway/southbound/orchestration/client.py
  - tests/unit_tests/gateway/test_business_southbound_dispatch.py
designs: []
design_note: 沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。
---

# 南向请求链路与客户端选择的可读性重构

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
两个模块都服务于客户端，现保留在 `southbound/orchestration/`，待迁移到 `clients/` 时再一起移动，避免两次改路径。

`mode.py` 负责模式读取、配置与扩展注册校验。`assembly.py` 的 `assemble_client` 是
`resolve_agent_server_client` 唯一的生产调用方，两个函数相邻。保留扩展优先级、显式 Runtime 失败和直连延迟构造。
`orchestration.mode` 和 `agent_client_mode` 显式导入旧函数时按需返回装配模块的同一函数，避免读取配置时引入装配依赖。
契约见[固定目标 WebSocket 客户端规约](../specs/southbound/S_03_static-client.md)。

基于 `0b236ac0f`，macOS、Python 3.11.18，使用 `uv sync --frozen --extra test` 安装依赖后验证。

- 18 个文件共 670 项定向单测通过，覆盖配置、注册、启动、延迟导入、固定直连、ADX 和 Runtime。
- `test_enterprise_static_network.py` 和 `test_link_tls_clients.py` 共 15 项本地集成测试通过。
- 独立目录安装 wheel，从四个入口分别导入，验证函数与异常身份、装配补丁及扩展路径不加载直连实现。未运行全仓测试或部署真实服务。

## P04　把公共入口和三个场景一起迁入 clients

2026-12-28。P03 已区分校验和装配职责，本次统一迁移到 `southbound/clients/`，直接从文件名查找启动或请求入口。
`clients/__init__.py` 只提供阅读指引，读取模式时无需加载业务分发或装配代码。
原 P05、P07、P09 的目录移动并入 P04，避免查一次发送还要跨两个包。三个场景保留原文件名和类名。
Static 的发送在 `static/client.py`，Managed 与 Delegated 的发送仍在各自的 `router.py`。
客户端改名、提取选址和 P11 的模式类型化分开实施。

| 新入口 | P04 移除的旧入口（省略 `agent_gateway.`） |
| --- | --- |
| `southbound.clients` 下的 `static`、`managed`、`delegated` | `southbound.orchestration` 下对应的三个子包，移除整个旧包 |
| `southbound.clients.base` | `southbound.client`、`common.client.agent_client` |
| `southbound.clients.mode` | `southbound.orchestration.mode`、`agent_client_mode` |
| `southbound.clients.assembly` | `southbound.orchestration.assembly`、`southbound.orchestration.client` |

修订 P04 草稿 `8203805d8` 的兼容方案。此前为 6 个旧模块保留了转发，原候选通过 1026 项定向单测、15 项集成测试及 9 个入口的导入检查。
仓内生产调用方已迁移，继续保留旧入口会让读者在多个路径间查找实现。本次删除表中的模块，同步迁移测试和补丁目标。
P02 的分片判定转发、P03 的选择函数转发和装配模块对 `SouthboundAgentClient` 的额外导出一并移除。
保留广播和请求 ID 克隆。公共分发、Static 和 Delegated 使用模块名记录日志，日志筛选规则需同步到 `southbound.clients` 下的新模块名。
AgentOS 的 `router_client`、`agent_manager` 扩展入口继续指向托管实现模块，日志名不变。
保留 ADX 的继承顺序、V2 实例查询的类型判断与 Runtime 扩展的依赖注入和按需转发。

[JiuwenSwarm !13482](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13482) 从 `agent_gateway` 导入 `AgentServerClient`，
从 `agent_gateway.runtime.events` 导入 `is_failed_agent_chunk`，沿用现有 pin。升级到包含 P04 的版本前，仍使用旧路径的扩展和脚本须迁移。

仅迁移公共入口的候选 `fca6630b5` 在 `0aca99c8d` 上应用 P03（!1343 的 `e757f4c87`）后验证本次修订。macOS、Python 3.11.18，使用 `uv sync --frozen --extra test`。

- 33 个文件共 1025 项定向单测通过。删除一项仅验证旧模块别名的用例，保留模式与 WebSocket 延迟加载检查，验证根包导出身份、扩展接管和拒绝、默认分发次数、流关闭和广播。
- `test_enterprise_static_network.py` 和 `test_link_tls_clients.py` 共 15 项本地集成测试通过。
- 检查 wheel 内容并在独立目录安装，确认 6 个旧模块均不可导入，顶层与 SDK 的客户端接口身份一致。
  使用该 wheel 验证 JiuwenSwarm `58df5a5ca1` 的客户端导入及 App Market 网关配置测试，20 项通过。未运行全仓测试或部署真实服务。

三个场景并入 P04 后，基于 `develop` 的 `c0f968152` 重放 P03 并验证。环境与上次相同。

- 50 个文件的定向单测和本地集成测试共 1683 项通过、7 项失败。失败均在 `test_web_proxy_channel.py`，本机无法绑定 `127.0.0.2`。
  在未改动的 `c0f968152` 以及只迁公共入口的版本上分别重跑该文件，两次都是 82 项通过、同样的 7 项失败。
- 从干净的源码快照构建 wheel，独立安装后验证 6 个旧模块和整个 `orchestration` 包已移除。核对根包和 SDK 的接口身份、AgentOS 两个模块的转发及补丁生效、ADX 和 Runtime 的继承关系。
- JiuwenSwarm `ed904cd911` 叠加 !13482 的 `58df5a5ca1`，使用该 wheel 验证 10 个 AgentOS 导出和扩展加载。8 个测试文件共 120 项及 18 个子测试通过。未改 pin，未运行全仓测试、构建下游离线包或部署真实服务。

P04 复核后撤回 `ccf158c9c` 在公共分发测试中额外添加的计数与断言，保留延迟加载和导出身份检查。
本系列后续纯迁移只调整导入、名称和补丁目标。职责或依赖变化时，仅补充直接相关的验证。
对照 P03 确认 `test_business_southbound_dispatch.py` 仅改动四行导入，与 `test_gateway_lazy_exports.py` 一起重跑，102 项通过。
