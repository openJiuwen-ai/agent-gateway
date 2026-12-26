---
id: F_20261225_1631_southbound-readability
title: 南向请求链路与客户端选择的可读性重构
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound, southbound/data, runtime, message_handler, startup, application]
files:
  - agent_gateway/runtime/events.py
  - agent_gateway/southbound/client.py
  - agent_gateway/southbound/data/websocket.py
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_gateway_lazy_exports.py
  - agent_gateway/southbound/selection.py
  - agent_gateway/southbound/assembly.py
  - agent_gateway/southbound/orchestration/mode.py
  - agent_gateway/southbound/orchestration/assembly.py
  - agent_gateway/southbound/orchestration/client.py
  - agent_gateway/agent_client_mode.py
  - agent_gateway/startup/deployment_profile.py
  - agent_gateway/application/services.py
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

## P03　从请求编排目录移出启动入口

启动时的选择规则移到 `southbound/selection.py`，装配与启动移到 `southbound/assembly.py`。
应用启动、部署画像、扩展和预处理调用方改用新路径。保留原有局部导入和 `websocket_factory`，
选择扩展时直接使用扩展返回的对象。模式类型化留到后续阶段。

旧路径使用模块别名，使旧路径上的补丁仍能作用于新实现。下表省略 `agent_gateway.` 前缀。

| 旧入口 | 实现 |
| --- | --- |
| `agent_client_mode`、`southbound.orchestration.mode` | `southbound.selection` |
| `southbound.orchestration.client`、`southbound.orchestration.assembly` | `southbound.assembly` |

2026-12-26 基于 `c7ed32532`，在 Windows、Python 3.11 下验证。

- 459 项定向单测、15 项本地集成测试通过，覆盖选择与装配、扩展注册、渠道绑定、直连、ADX 和 Runtime。ADX 文件用例使用 Git 自带的 `sh`。
- 将构建的 wheel 安装到独立目录，分别从新入口和两组旧入口开始导入，核对模块身份、补丁可见性及延迟构造。未运行全仓测试或部署服务。
