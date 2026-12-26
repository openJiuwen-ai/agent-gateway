---
id: B_20261226_1931_websocket-push-task-owner
title: WebSocket 退订时遗漏同轮推送任务
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files: [agent_gateway/southbound/data/websocket.py, tests/unit_tests/gateway/test_agent_client.py]
designs: []
design_note: 按现有 WebSocket 连接规约修复推送任务收尾，不改变接口、线协议或排序键。
---

# WebSocket 退订时遗漏同轮推送任务

## 现象与影响

接收循环连续读到同一轮的两帧。第一帧处理器等待 I/O，第二帧已排队但还没有开始等待第一帧。
此时调用 `stop_push()`，旧处理器可能在退订返回后继续投递。同键重新订阅时，下一帧还可能等待一个已取消的旧任务而丢失。
`disconnect()` 调用相同的推送清理逻辑。

## 根因与修复决策

按 [S_04_websocket-connection](../../specs/southbound/S_04_websocket-connection.md) 的任务与退出约束，连接负责收尾。
原实现只取消各排序键的尾任务，依赖等待链向前传递取消。尚未启动的尾任务既不能传递取消，也不会执行 `finally`；
反过来，已开始等待的后继又可能把取消传回正在主动退订的处理器。

连接单独登记全部推送任务，完成后移除。清理时清空排序索引，取消并等待当前任务以外的已登记任务。
同轮仍等待前一帧，用 `shield` 隔离反向取消。尾项仍在投递的 `finally` 中按身份移除：
只用完成回调移除会留下一个调度间隙，此时接收循环可能让新帧等待刚刚自行取消的旧处理器。

## 回归证据与适用范围

- Windows、Python 3.14.0，基线 `0aca99c8d` 与本次修复。`test_agent_client.py` 的接收循环替身控制两帧时序，
  基线的退订、断开用例均观察到首帧仍在等待；修复后验证取消、同键恢复、处理器自行退订和自行取消后的新帧。
- `tests/unit_tests/gateway/` 下的 `test_agent_client`、`test_agent_cleanup_trace`、`test_agent_client_reconnect_headers`、
  `test_agent_preparation_trace`、`test_managed_websocket_pool`、`test_static_southbound_client`、
  `test_southbound_transport`、`test_message_handler_cron_push`：基线 143 项通过，候选 147 项通过。
- 本机 WebSocket 回环 12 次，每次同轮 64 帧、独立轮 1 帧，分别退订或断开，旧任务和尾索引均清空；
  其中 6 次重新订阅后各 32 帧按序送达。直接调度同键任务验证处理器自行退订 100 轮，含 10 轮各 1024 帧。
- 未连接真实 AgentServer。若变更接收循环调度、排序等待或退订入口，需重验以上时序。
