---
id: F_20261230_1312_websocket-handshake-retirement
title: 南向 WebSocket 按连接代次管理在途握手和失败清理
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/websocket.py
  - tests/unit_tests/gateway/test_e2a_proxy_reconnect.py
designs: [D-20261230-1308-websocket-handshake-retirement]
---

# 南向 WebSocket 按连接代次管理在途握手和失败清理

2026-12-30，Refs #121。按 `D-20261230-1308-websocket-handshake-retirement` 方案 A 实施，
不改变[固定目标编排](../specs/southbound/S_03_static-client.md)或 E2A 线协议。
补充[连接规约](../specs/southbound/S_04_websocket-connection.md)和中英文协议参考中的重连说明。

## 实施与取舍

`WebSocketConnection` 在重连锁等待、取得套接字、首帧处理和失败清理时使用原连接代次。
拨号方关闭迟到且尚未发布的套接字。显式断开在异步收尾之前清除地址、请求头和就绪状态。
同代失败复用 `_clear_connection`，不再调用会推进代次的 `disconnect`，避免误拒绝仍可重试的等待者。
未新增锁、后台任务或探测；增加的是握手和重连慢路径上的常数次比较。正常连接复用和逐帧路径不变。

仅检查写入代次无法阻止过期握手先发布连接。未让断开等待重连锁或取消业务任务，
以免延迟停机或改变取消的归属。无设计方向变化。

## 验证

基线 `77a34a4bd` 与本项工作树，Windows、Python 3.14.0、pytest 9.1.1。
使用 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf --durations=3`
依次运行以下文件。基线 257 项、候选 262 项全部通过。

- `tests/unit_tests/gateway/`：`test_agent_client.py`、`test_agent_client_reconnect_headers.py`、
  `test_e2a_proxy_reconnect.py`、`test_e2a_proxy.py`、`test_e2a_proxy_trace.py`、
  `test_static_southbound_client.py`、`test_enterprise_static_dispatch.py`、`test_southbound_transport.py`、
  `test_managed_websocket_pool.py`、`test_gateway_transport_trace.py`。
- `tests/unit_tests/extensions/test_adx_router_network.py`。
- `tests/integration/gateway/`：`test_enterprise_static_network.py`、`test_link_tls_clients.py`、
  `test_gateway_message_trace.py`。

V1 至 V3 的本机 WebSocket 服务和受控时序对照见[故障记录](../bugfix/southbound/B_20261230_1312_websocket-handshake-retirement.md)。
含测试的反向依赖守卫无新增命中。未跑全仓或接入真实 AgentServer。
本项不撤销已写出的帧、不主动打断网络拨号，不提供并发显式建连的串行化。
调整握手发布、重连锁或断开代次时应重验迟到握手、同代恢复和断开后重新建连。
