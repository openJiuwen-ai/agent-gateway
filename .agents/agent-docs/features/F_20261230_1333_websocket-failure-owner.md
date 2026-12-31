---
id: F_20261230_1333_websocket-failure-owner
title: 南向 WebSocket 按连接代次处理收发故障
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/websocket.py
  - tests/unit_tests/gateway/test_agent_client.py
  - tests/unit_tests/gateway/test_e2a_proxy_reconnect.py
  - tests/unit_tests/gateway/test_agent_preparation_trace.py
  - tests/integration/gateway/test_gateway_message_trace.py
designs: [D-20261230-1323-websocket-failure-owner]
---

# 南向 WebSocket 按连接代次处理收发故障

2026-12-30，Refs #121。[设计](../designs/active/D-20261230-1323-websocket-failure-owner/design.md)
约束哪个收发任务有权报告故障；已派发的通知仍由[原回调任务机制](F_20261225_1252_websocket-disconnect-callback-ownership.md)管理。
当前契约见[连接规约](../specs/southbound/S_04_websocket-connection.md)和中英文 E2A 参考。

## 决策与设计偏差

`WebSocketConnection` 创建接收任务时绑定代次，避免旧任务第一次运行或退避返回时读到新连接。
收发双方在同一故障入口使用已有队列锁。首次报告推进代次、清除就绪状态、向等待队列投递失败；
锁外派发断连通知。旧写入仍向原请求报告错误，不能重置新连接。不等待旧 I/O 结束再恢复，
也不把去重放到托管池：前者可能阻塞恢复，后者保护不了直连请求。

设计第 2 步原拟增加发送参数。首次扩展回归发现追踪替身依赖私有方法签名。
实际保留 `_send_wire_payload(payload)`，在写锁内与套接字一起读取代次。
从请求代次检查到读取之间无异步让出点，异常处理使用写入前的值。接收任务的测试替身显式接收代次。
每次发送增加一次读取，接收循环增加常数次比较，不增加网络请求、锁或后台任务。

## 验证与限制

Windows、Python 3.14.0、pytest 9.1.1。`python -m pytest --no-cov -q -o log_cli=false
--tb=short --show-capture=no -rsf --durations=3`，以下文件名均带 `test_` 前缀和 `.py` 后缀：

- `tests/unit_tests/gateway/`：`agent_client`、`agent_client_reconnect_headers`、`e2a_proxy_reconnect`、
  `e2a_proxy`、`e2a_proxy_trace`、`static_southbound_client`、`enterprise_static_dispatch`、
  `southbound_transport`、`managed_websocket_pool`、`gateway_transport_trace`、`agent_cleanup_trace`、`agent_preparation_trace`。
- `tests/unit_tests/extensions/`：`adx_router_network`。
- `tests/integration/gateway/`：`enterprise_static_network`、`link_tls_clients`、`gateway_message_trace`。

基线 `77a34a4bd` 305 项通过，候选 308 项通过。含测试的反向依赖守卫无新增命中。
三项新增代理回归在基线均失败；单次与流式本机 WebSocket 对照见[故障记录](../bugfix/southbound/B_20261230_1329_websocket-failure-owner.md)。
未跑全仓、真实 AgentServer 或企业集群。未改变并发显式建连、握手或阻塞 I/O 的终止策略。
修改收发、重连或追踪路径时需重验上述时序。
