---
id: F_20261228_2328_websocket-push-order-wait
title: WebSocket 同轮推送只等待前帧结束
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/websocket.py
  - tests/unit_tests/gateway/test_agent_client.py
designs: []
design_note: 在现有连接任务归属下修正排序等待，不改变线协议、排序键或退订策略。
---

# WebSocket 同轮推送只等待前帧结束

2026-12-28，Refs #121。依据[连接规约](../specs/southbound/S_04_websocket-connection.md)，
由连接直接取消并回收推送任务。[已有回归](../bugfix/southbound/B_20261226_1931_websocket-push-task-owner.md)
补入了前一帧自行取消时后续帧已排队的时序与本机回环对照。

## 决策

固定目标和托管连接都使用 `WebSocketConnection._schedule_server_push`。排序依赖的是前一帧结束，
不依赖其返回值或取消结果。仅在同键前驱尚未结束时用 `asyncio.wait` 等待一个任务，
不再用 `shield` 读取其结果。直接吞掉 `CancelledError` 会把退订对当前等待者的取消也吞掉。
仍由 `_clear_push_tasks` 负责显式取消，不增加任务、全局锁、跨轮等待或接收循环内的阻塞。

## 验证

Windows、Python 3.14，基于 `0165fd471`，执行 `python -m pytest --no-cov -q -o log_cli=false`：

- `tests/unit_tests/gateway/` 下 `test_agent_client`、`test_agent_cleanup_trace`、
  `test_agent_client_reconnect_headers`、`test_agent_preparation_trace`、`test_managed_websocket_pool`、
  `test_static_southbound_client`、`test_southbound_transport`、`test_message_handler_cron_push`、
  `test_message_handler_stream_cancel`、`test_gateway_transport_trace`、`test_e2a_proxy`、
  `test_e2a_proxy_trace`、`test_e2a_proxy_reconnect`、`test_business_southbound_dispatch`：460 项通过。
- `tests/integration/gateway/` 的 `test_enterprise_static_network.py` 和 `test_gateway_message_trace.py`
  选择 `-k "enterprise_fixed_target or websocket or agent_server_socket"`：3 项通过。含测试的反向依赖守卫新增 0 处。
- 单独调度同一请求键 1024 帧，147 个处理器自行取消，其余 877 帧按序到达，结束时任务和尾索引均为空。

未连接外部 AgentServer，未测线上吞吐。若调整按键排序、帧投递或取消归属，需复核主动退订和单帧取消两种路径。
