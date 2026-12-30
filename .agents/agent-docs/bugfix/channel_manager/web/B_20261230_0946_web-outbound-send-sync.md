---
id: B_20261230_0946_web-outbound-send-sync
title: 出站隔离用例在快连接记录最终帧前误报丢帧
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py
designs: []
design_note: 测试等待开始信号却断言完成状态，不涉及生产契约。
---

# 出站隔离用例在快连接记录最终帧前误报丢帧

`WebChannel._broadcast_to` 只负责入队。独立写任务进入 `_Peer.send` 就置位 `started`，
之后仍要等待 `release` 并让出执行权，最后才追加帧。测试可能先恢复，看到空列表而非 `chat.final`。
这与[既有记录](../../../features/F_20261218_1455_ag-ui-shared-thread-store.md)的失败位置一致。

2026-12-30，直接在同一事件循环中重复调用
`test_slow_connection_overloads_alone_and_is_closed_with_1013`，每次创建独立渠道和两条连接。
`e010ec5ec` 在 `fast.events` 处 30 次均失败；[修改同步点](../../../features/F_20261230_0946_web-outbound-send-sync.md)
后 30 次均通过。另在独立进程内让替身收到最终帧时只置位 `started` 就返回，测试按原一秒上限超时，
说明没有把发送开始误认成成功。结论仅针对替身记录，不能据此推断真实网络投递时延。
