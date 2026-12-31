---
id: B_20261230_1800_xiaoyi-keepalive-delivery
title: 小艺双路保活失败后误续期导致团队消息未进入推送
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/xiaoyi]
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - tests/unit_tests/gateway/test_xiaoyi_team_delivery.py
designs: []
design_note: 修正单通道内部对保活写入结果和路由有效性的判断，不新增降级策略。
---

# 小艺双路保活失败后误续期导致团队消息未进入推送

## 现象和根因

`_send_agent_response` 只记录失败，保活循环无法区分写入成功与失败。双路都写不进去时仍刷新活动时间，
后续团队消息被判为在线，跳过已有的推送路径。此外，首路发送时如任务完成或被替换，原先只在两路
都发完后才复查，第二路仍可能收到旧任务的 working 状态。

## 复现和验证

`2616fd3d5` 上运行 6 个保活场景，双路全失败、首路期间任务结束和替换 3 项失败。
仅使用发送结果可以修正第一种，仍有后两种失败。按[实施记录](../../features/F_20261230_1800_xiaoyi-keepalive-delivery.md)
在各路发送前复查并保护最终写回后，6 项通过。

本机回环使用 `_create_xiaoyi`、`ChannelManager`、真实订阅表、`dispatch_to_session` 和 HTTP 接收端。
用模块时钟模拟第 100 秒入站，第 150 秒保活，两个本机 WebSocket 分别保持或关闭，投递前重连关闭的线路。
第 161 秒投递同一团队消息，窗口为 60 秒。双路失败时基线将活动时间改为 150，对端收到两份 WS 正文，
无 HTTP 推送；修复后活动时间仍为 100，只收到一次 HTTP 推送，地址与正文正确。
另三种至少一路成功的组合均更新到 150，正文走两路 WS，未重复推送。此验证不代表手机端确认接收。
