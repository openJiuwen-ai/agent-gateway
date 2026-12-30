---
id: S_10_wecom-batch-retirement
title: 企业微信数字分身入站批次规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom, channel_manager/im_platforms]
files: [agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py, agent_gateway/channel_manager/im_platforms/inbound_dispatch.py]
updated: 2026-12-30
---

# 企业微信数字分身入站批次规约

## 范围与不变量

- 适用于 `WecomChannel` 数字分身模式下进入正合并窗口的群聊和私聊文本。控制指令、非正窗口和非分身消息直接处理。
- 同一会话、同一发送者的新文本重置计时，保留内容和消息 ID 的入批顺序；旧计时器不得取走新窗口。不同键独立。
- 仅当前运行客户端可通过文本或混排回调创建窗口。占位发送挂起期间发生停止或客户端更换，旧消息不得再入批。SDK 自行重连不等于渠道停止。

## 交付与停止

1. 到期出表不等于交付。渠道持有延迟任务直到完成，待处理私聊恢复与普通文本共用交付边界。
2. `dispatch_inbound_message` 通过身份、准入后，在调用注册回调或总线路由前同步执行可选的
   `claim_delivery()`。返回假则两者均不调用，检查与交接之间不得挂起；未传入时保留原行为。
3. 交付与停止只能有一方取得同一批次。`stop()` 首次等待前撤销未交付任务并清空窗口，
   不取消已开始的业务回调。停止不等待当前任务；其他被取消任务合计最多等待 1 秒，
   超时后仍不得交付。该上限仅针对批次，不是整个渠道的停机时限。
4. 连接仍可用时，已交付请求的流式终帧沿用原流；断开后清理该连接的流引用。
5. 撤销不补发，不回滚已记录的记忆、去重、配置或外部占位。入站批次不负责[群回执](S_01_wecom-ack-lifecycle.md)。

## 验证入口

`test_wecom_batch_retirement.py` 验证合并、交接和停止竞态；`test_optional_channels_lifecycle.py`
验证换绑；`test_im_inbound_dispatch.py` 约束默认分发语义。
参见[实施记录](../../features/F_20261230_1628_wecom-batch-retirement.md)及[故障复现](../../bugfix/channel_manager/B_20261230_1628_wecom-batch-retirement.md)。
