---
id: S_08_dingtalk-file-batch
title: 钉钉直接发送文件的批次规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py]
---

# 钉钉直接发送文件的批次规约

适用于 `DingTalkChannel.send` 的 `chat.file`、`chat.media` 以及 `chat.final` 正文后的工作区附件。
不适用于持久投递或群空间上传。最近修订：2026-12-30。

- I-1：`_send_file_message` 复用原消息的会话和请求 ID，顺序处理已选路径。仅在媒体消息
  发送成功后登记归一化路径，上传成功或失败通知成功都不能替代发送成功。同一渠道实例中，
  已登记路径在该请求记录有效时跳过。等待凭据后及发送后续文件前复查记录，不保证并发互斥。
- I-2：单个文件发送失败时向原会话尝试发送通知。通知成功则继续；通知抛出普通异常也继续，
  在正常遍历结束并执行记录回收后向调用方抛出首个通知异常。后续通知失败不得覆盖它。
- I-3：取消立即向上传播，不继续发送，也不以暂存的异常替代取消。批次失败或取消不能撤销
  已完成的投递。不自动重试，不保证远端未确认的请求没有产生副作用。

[故障与回归入口](../../bugfix/channel_manager/B_20261230_1509_dingtalk-file-batch.md)。
文件服务的读取及上传约束另见 [S_04](S_04_dingtalk-upload-io.md)。
