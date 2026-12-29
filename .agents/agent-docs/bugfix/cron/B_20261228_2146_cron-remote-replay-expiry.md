---
id: B_20261228_2146_cron-remote-replay-expiry
title: 只接收远端 Cron 直播帧的副本未回收去重记录
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/delivery/live_bus.py
  - tests/unit_tests/gateway/test_cron_live_bus.py
designs: []
design_note: 沿用既有空闲回放过期和订阅隔离规则，不改变帧格式与 Redis 协议。
---

# 只接收远端 Cron 直播帧的副本未回收去重记录

在发布和订阅分属不同副本时，订阅端通过桥接或 Redis 列表收到帧。两条路径均可写入 `_seen`，
却不会建立本地发布的 `_replay`。最后退订仅检查 `_replay`，导致 `_seen` 永久错过按需过期。
另一个入口是先退订、后收到 Redis 列表：即便同一会话已重新订阅，旧队列也不能再写入会话去重记录。

在 `974299ddd` 上增加或加强 `test_cron_live_bus.py` 的三个检查，分别复现到期重发为空、
远端回放未登记截止时间、已退订队列收到迟到帧。只检查会话是否仍有订阅者不能识别已替换的队列。
修复后使用原队列判断归属，并让仅有去重记录的会话也遵守最后退订起算的 TTL。

固定时钟，给 2000 个会话各订阅、注入一条其他副本的 `chat.final` 再退订，TTL 为 10 秒。
推进至第 11 秒重新订阅以触发清理。基线保留 2000 个旧窗口、重发投递 0 次；
候选保留 0 个旧窗口、重发投递 1 次。该对照使用真实帧解码与本地队列，不测 Redis 网络或进程内存字节数。
验证范围见[过期索引记录](../../features/F_20261219_1709_cron-replay-expiry.md)。
