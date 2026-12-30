---
id: B_20261228_2117_xiaoyi-push-window-owner
title: 小艺团队推送在等待 webhook 时收到的新消息无人发送
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms/xiaoyi
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - tests/unit_tests/gateway/test_xiaoyi_team_delivery.py
designs: []
design_note: 沿用每用户一个推送任务的既有规则，修复任务提前退出与旧任务误清理。
---

# 小艺团队推送在等待 webhook 时收到的新消息无人发送

2026-12-28，Refs #121。影响有推送地址的小艺离线团队用户。

## 复现与根因

在 `df081d333` 用事件暂停第一批 `send_push`，通过 `XiaoyiChannel.send` 再送两条到同一用户。
第一批已取走缓冲，后两条写入新缓冲；此时任务尚未结束，入队方不会新建任务。
第一批结束后直接删除任务登记，剩余两条消息、零个发送任务。若无后续消息触发，用户收不到这两条。
另一个时序是通道停止后立即复用，旧任务在退出时按用户键删除了新任务的登记。

## 修复与证据

[实施记录](../../features/F_20261228_2117_xiaoyi-push-window-owner.md)说明任务归属。
只处理新一批，不重发结果未知的前一批，避免重复通知。`test_push_during_webhook_is_sent_in_next_window`
覆盖首批成功和抛错，`test_stopped_push_worker_cannot_unregister_replacement` 覆盖替换时序。
基线三例全部失败，修复后通过。

另用 `_create_xiaoyi`、`ChannelManager`、真实订阅表和 `dispatch_to_session` 连接本机 HTTP 接收端，
将测试合并窗口缩短至 15 毫秒。暂停 A 的首批请求，依次发送 A2、A3、B1，再释放首批。
首批分别返回 200 和 503 时，接收端均依次收到 A1、B1、合并的 A2 与 A3，地址各自正确，
最后无待发缓冲和登记任务。该检查只验证发出的 HTTP 请求，不保证外部平台接收或失败补偿。
