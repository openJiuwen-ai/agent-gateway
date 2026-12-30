---
id: B_20261230_1148_feishu-card-finalization
title: 飞书卡片写失败漏关及并发收尾重复请求
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/feishu]
files:
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_streaming_card.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
designs: [D-20261230-1139-feishu-card-finalization]
---

# 飞书卡片写失败漏关及并发收尾重复请求

## 现象与原因

处理结束后渠道删除了会话，已发出的卡片却可能仍在生成中。`finalize` 在等待后台刷新或写最终正文时
遇错会跳过 `close_card`；写失败后本地 `_closed` 还会使再次调用看起来成功。两个并发调用都能越过
`_closed` 检查，写锁只串行化单次写入，无法防止重复提交。投递取消则可能让停机找不到在途工作。

另一处竞争来自同键的旧等待者。只保护会话字典还不够：旧调用返回成功后重新写入的终态标记
会吞掉新卡的结束帧。[终态规约 §4.4](../../specs/message_handler/S_01_processing-status-dedup.md)
约束标记与当前会话的关系，不能仅以调用返回为准。

## 复现与修复

Windows / Python 3.14，`ce4c8f871`。阻塞正文写入后再次收尾，旧实现写了两次；延迟刷新失败时
关闭调用为零。阻塞关闭并取消发送后，停机提前返回。终态收尾中替换同键会话，旧实现清掉了新卡。
首次仅保护清表的修改仍会写入旧标记，补充断言确认后把登记也限制到没有同键新卡时。

按 [D-20261230-1139-feishu-card-finalization](../../designs/active/D-20261230-1139-feishu-card-finalization/design.md)
让同卡共用一次收尾并保留首错。通过 `FeishuChannel.send` 依次发送忙态、正文增量 `answer`、结束帧，
使用真实 CardKit 客户端和模拟 HTTP 应答，观察发出的请求、终态及普通消息回落：

| 应答 | 主仓 | 候选 | 两侧结果 |
| --- | --- | --- | --- |
| 全成功 | PUT 1、PATCH 2 | 相同 | 摘要 `answer`，成功登记，重复结束没有回落 |
| PUT 失败，PATCH 成功或失败 | 只有 PUT 1 | PUT 1、空摘要 PATCH 2 | 无标记，回落一次 |
| 仅 PATCH 失败 | PUT 1、PATCH 2 | 相同 | 无标记，回落一次 |

每组仅发一张流式卡，停机后没有在途收尾。只核对网关请求与本地状态，不据此推断平台实际展示。
覆盖范围与剩余风险见[实施记录](../../features/F_20261230_1148_feishu-card-finalization.md)。
