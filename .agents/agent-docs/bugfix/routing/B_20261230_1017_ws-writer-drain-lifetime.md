---
id: B_20261230_1017_ws-writer-drain-lifetime
title: WebSocket 排空期间中断遗留队列或误取消注销
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [routing]
files: [agent_gateway/routing/base_ws_channel.py, tests/unit_tests/routing/test_base_ws_channel_cancellation.py]
designs: [D-20261230-1010-ws-writer-drain-lifetime]
---

# WebSocket 排空期间中断遗留队列或误取消注销

## 复现与根因

2026-12-30，`cec0a160c`。发送阻塞后进入 `unregister_ws`，确认 `ws_by_id` 已为空、写任务仍未完成。取消注销或单独取消写任务后，任务和队列各残留一项。重复注销已取不到 ID。单独取消写任务或并发停机时，未收到取消请求的注销协程也会报 `CancelledError`，因为它在直接等待子任务。

批量停机先取消两条任务，逐个先弹出任务再等待，最后才删除队列。让两条任务在处理取消时都等待事件，再取消停机，只中断了第一条的等待，另一任务仍在运行。第二次停机只按任务表枚举，找不到第一条残留队列。

## 决策与回归

不捕获并忽略 `CancelledError`，也不只在单连接路径补 `finally`。用 `gather(return_exceptions=True)` 区分子任务和调用方取消，成批等待，退出时同步清理已取得的登记。初版还等待已结束的任务：先后两次运行事件循环，各登记一条连接，停机时报跨循环 `ValueError`。保留只等未结束任务的原约束。

`test_unregister_while_writer_is_sending` 覆盖三种取消来源；`test_shutdown_all_writers_propagates_caller_cancellation` 同时检查旧任务结束、新连接和追踪保留。满队列零窗口和两次 `asyncio.Runner` 分别验证超时及旧任务边界。环境、对照和重验条件见 [实施记录](../../features/F_20261230_1017_ws-writer-drain-lifetime.md)。
