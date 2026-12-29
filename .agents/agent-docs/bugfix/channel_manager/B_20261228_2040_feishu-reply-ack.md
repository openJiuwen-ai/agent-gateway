---
id: B_20261228_2040_feishu-reply-ack
title: 飞书停止后仍有数字分身回执在运行，迟到的主回复还能追加回执
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/feishu]
files: [agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py, tests/unit_tests/channel/test_feishu_reply_ack.py]
designs: []
design_note: 恢复单渠道 stop 清理后台任务的职责，不修改消息或共享协议。
---

# 飞书数字分身回执越过渠道停机边界

2026-12-28，在 `f932addf4` 上用 `FeishuChannel.send()` 派发数字分身私聊主回复，替换平台发送接口，
用事件确认群回执进入等待后调用 `stop()`。追问确认和普通群确认两个场景中，停止返回时回执任务仍在等待。
另在主回复发送期间停止渠道，无论是否重启同一实例，旧回复返回时都再次调用追问确认。
这是本地可复现的协程状态和调用行为，不代表已在真实群中观察到重复投递。

两处 `create_task` 没有把任务交给渠道，进度提示的 `cancel_all()` 也不管理这两类回执。
仅检查 `_stopping` 不足以处理迟到的发送结果：该标志在 `stop()` 返回前就已复位。
现在以本次运行持有的任务集合区分停机前后的发送，详见[实施和回归](../../features/F_20261228_2040_feishu-reply-ack.md)。
已经提交给同步 SDK 的请求无法由取消协程撤销，此边界没有变化。
