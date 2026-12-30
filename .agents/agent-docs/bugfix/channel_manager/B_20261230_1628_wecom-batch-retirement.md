---
id: B_20261230_1628_wecom-batch-retirement
title: 企业微信热重配后原实例继续投递合并文本
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom, channel_manager/im_platforms]
files: [agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py, agent_gateway/channel_manager/im_platforms/inbound_dispatch.py]
designs: [D-20261230-1622-wecom-batch-retirement]
---

# 企业微信热重配后原实例继续投递合并文本

## 现象与根因

在 `2616fd3d5` 上通过 `ChannelManager.set_conf` 启用企微数字分身，从注册的 SDK 文本回调放入消息，
更换 `bot_id` 并确认同键实例已替换，再让旧窗口到期。旧 `handle_message` 调用计数为 1，预期为 0。
SDK 只等待其事件处理器；渠道另建的计时任务没有随之退出。原回调仍引用管理器，
管理器查询渠道 ID 时已能找到新实例。仅依靠注册表检查无法区分来源。

窗口到期时还会先出表再等待身份和准入。基线上分别暂停两个阶段，停机后释放，
普通文本仍进入总线，恢复私聊仍触发注册回调。仅清窗口或依靠协作式取消不足以阻断这两个出口。

## 修复与复验

按 `D-20261230-1622-wecom-batch-retirement` 将撤销权留在渠道，直到准入通过并同步交接。
在同基线候选上，替换实例前旧计时器已结束；模拟扩展吞取消及超时后跨重启返回，均无旧投递。
已交接的回调可以完成。SDK 1.0.8 离线对照另见[实施记录](../../features/F_20261230_1628_wecom-batch-retirement.md)。

后续若窗口释放、渠道换绑或分发顺序改变，按[入站批次规约](../../specs/channel_manager/S_10_wecom-batch-retirement.md)
复查从创建到实际交付的整个任务周期。取消不能撤销此前的占位和记忆写入，未验证真实平台重投。
