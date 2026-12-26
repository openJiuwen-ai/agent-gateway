---
id: F_20261225_1631_southbound-readability
title: 南向请求链路与客户端选择的可读性重构
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound, southbound/data, southbound/orchestration, runtime, message_handler]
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
