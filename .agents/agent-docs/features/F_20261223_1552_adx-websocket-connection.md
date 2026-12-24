---
id: F_20261223_1552_adx-websocket-connection
title: 一体机托管连接与南向编排解耦
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [extensions/adx, routing, southbound/orchestration, southbound/orchestration/managed, southbound/data, enterprise/capabilities/experts]
files: [agent_gateway/extensions/adx/router_client.py, agent_gateway/southbound/orchestration/managed/router.py, agent_gateway/southbound/orchestration/assembly.py, agent_gateway/southbound/data/managed_websocket.py, agent_gateway/enterprise/capabilities/experts/outbound_packages.py, agent_gateway/routing/agent_client.py, tests/unit_tests/extensions/test_adx_router_network.py, tests/unit_tests/extensions/test_agentos_router.py, tests/unit_tests/gateway/test_channel_sync.py]
designs: []
design_note: 按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。
---

# 一体机托管连接与南向编排解耦

2026-12-23，基于 `upstream/develop` 的 `883143df0` 实施 [#477](https://gitcode.com/openJiuwen/agent-gateway/issues/477) 的托管连接部分。延续[客户端合并](F_20261221_1037_adx-managed-client.md)确定的单一编排入口。当前约束见[一体机 ADX 托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

## 改动前后

| 关注点 | 改动前 | 改动后 |
| --- | --- | --- |
| 池中对象 | ADX 和通用托管路由都选择兼容客户端。它同时继承连接和编排接口，实际收发由连接实现。 | 池默认创建 `WebSocketConnection`。ADX 工厂只补充入口 TLS 和握手追踪。 |
| 企业专家包 | 兼容客户端覆写连接的预处理方法，在收发阶段查机器人绑定。 | 装配时按产品版本选择预处理函数，托管编排按信封调用。企业能力模块负责查绑定和覆盖字段，固定地址兼容类复用该实现。 |
| 失败处理 | 预处理在 WebSocket 发送方法内执行，向外抛出的超时会进入连接故障判断。 | 普通请求在取得实例引用后、从池取连接前完成预处理。回调向外抛出超时时释放引用，不触发实例网络故障清理。渠道同步保留各自的失败处理。 |

普通请求在取连接前查绑定，避免异步查询期间持有已从池中移除的连接。若随后建连失败，本次查询可能已发生。绑定结果不随连接缓存。企业版固定地址装配、Runtime 委托、个人版固定地址和公共抽象接口均沿用原行为。

## 验证

Windows、Python 3.11.9，使用 `uv sync --frozen --extra test --offline --python 3.11`。在测试进程的 PATH 中加入 Git for Windows 的 `sh`，执行 `python -B -m pytest --no-cov -o log_cli=false --tb=short -q` 加以下范围。

- `tests/unit_tests/extensions/` 下的 `test_adx_*.py`、`test_agentos_router*.py`、`test_agentos_ssh_relay.py`、`test_southbound_route_contract.py`、`test_runtime_package_consistency.py`。
- `tests/unit_tests/gateway/` 下的 `test_agent_client*.py`、`test_southbound*.py` 及 ADX 身份、应用装配、业务分发、渠道同步、客户端注册、部署配置、专家包、传输追踪、托管连接池、Runtime 装配和固定目标用例。
- `tests/integration/gateway/test_link_tls_clients.py` 中的两项 ADX 测试。

改动前，默认工厂与本地 WSS 回环的两处类型断言均检出池内对象仍是 `SouthboundAgentClient`。改动后，预热结束时已有一次握手和一条就绪连接，尚未查询专家包或发送业务请求。单次和流式请求复用这条连接，各按对应机器人查询一次，服务端依次收到绑定列表和空列表。单独注入预热建连超时后，用例在首个业务请求前即检出握手次数为零。推送与响应分别送达。初始同步和配置广播均经过预处理。

| 超时位置 | 验证结果 |
| --- | --- |
| `db_queries.list_records` 查询机器人绑定时超时 | `packages_for_bot` 沿用已有异常处理，返回空列表覆盖客户端传入值。WSS 服务端收到两条带空列表的请求，单次和流式响应均正常完成。 |
| 注入的预处理回调向 `ManagedRouter` 抛出 `TimeoutError` | 单次和流式均未发包，实例保持就绪且活动引用归零。 |

检视后复跑 909 项，904 项通过。其余 5 项在建立工作区符号链接时遇到 Windows 权限错误 `WinError 1314`。用同一解释器和依赖，在独立的 `883143df0` 工作树复跑，5 项均在创建符号链接时失败。未跳过测试或修改权限。

另用 `test_adx_router_network._network` 提供的本地路由执行一次 `MessageHandler.process_stream` 冒烟验证。一个 `chat.send` 请求经过一次公共分发和一次 WSS 发送，消息队列收到序号为 0、1、2 的三个分片，结束后实例仍就绪且活动引用归零。

验证使用模拟 ADX 控制端和本地 WSS 服务，未连接真实一体机，未运行全仓测试。
