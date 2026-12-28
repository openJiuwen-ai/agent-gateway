---
id: F_20261228_2050_websocket-cancel-expiry
title: WebSocket 按请求 ID 持有取消标记的到期动作
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/constants.py
  - agent_gateway/southbound/data/http_sse.py
  - agent_gateway/southbound/data/websocket.py
  - tests/unit_tests/gateway/test_agent_client.py
  - tests/unit_tests/gateway/test_dingtalk_lifecycle_delivery.py
designs: []
design_note: 仅整理南向数据面内部到期动作的归属，不调整协议、业务重试、超时或队列分发契约。
---

# WebSocket 按请求 ID 持有取消标记的到期动作

## 范围与决策

固定目标与托管连接都经过 `WebSocketConnection._request_exchange`。在队列身份检查通过后，
弃单或流结束只为本窗口首次登记的 ID 建立一个 `TimerHandle`。同一事件循环同步执行到期删除或断开撤销，
不再为每次结束启动睡眠任务，也不再单独维护和等待任务集合。每帧仍只按 ID 查询，不增加扫描或等待。
保留正常非流式响应立即复用、同 ID 在途拒绝及原有诊断。见 [连接规约](../specs/southbound/S_04_websocket-connection.md)
和 [串线复现](../bugfix/southbound/B_20261228_2050_websocket-cancel-expiry.md)。

两种传输原已约定相同的两秒时长，改由 `data/constants.py` 提供。只共享时长：
HTTP 重试可主动清标记，WebSocket 不能因新队列注册而放行迟到帧。钉钉重投测试移除旧私有清理方法替身，显式断开连接。

## 验证

- Windows、Python 3.14.0、`PYTHONUTF8=1`。基于 `df081d333`，运行 `python -m pytest --no-cov -q`，
  370 项单测与 3 项本机集成测试通过。单测范围为 `tests/unit_tests/gateway/` 下的 `test_agent_client`、
  `test_agent_client_reconnect_headers`、`test_dingtalk_lifecycle_delivery`、`test_managed_websocket_pool`、
  `test_gateway_transport_trace`、`test_agent_preparation_trace`、`test_e2a_proxy`、`test_e2a_proxy_trace`、
  `test_e2a_proxy_reconnect`、`test_southbound_transport`、`test_static_southbound_client`、`test_business_southbound_dispatch`，
  以及 `extensions/test_southbound_route_contract.py`、`enterprise/audit/test_gateway_audit_events.py`。
- `tests/integration/gateway/` 下 `test_real_websocket_wire_has_sdk_parent` 和
  `test_preparation_headers_reach_real_websocket_handshake` 覆盖本机握手及流式、非流式收发。
  串线时序由可控时钟和套接字替身验证，未联调真实 AgentServer 或外部钉钉服务。
- 依赖守卫含测试，基线外新增 0 处。未进行吞吐或延迟测量。
