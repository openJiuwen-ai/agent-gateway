---
id: B_20261230_1509_dingtalk-file-batch
title: 钉钉文件失败通知异常中断后续附件
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files:
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - tests/unit_tests/channel/test_dingtalk_file.py
designs: [D-20261230-1505-dingtalk-file-batch]
---

# 钉钉文件失败通知异常中断后续附件

在 `2616fd3d5` 上通过 `DingTalkChannel.send` 发送两个文件。第一份上传失败后，
`_send_file_message` 在异常处理块内直接等待 `_send_file_notification`。
`_send_media_message` 遇到非 200 响应会抛错，网络异常也会传出。通知异常直接退出循环，
第二份未尝试，批末回收未执行。[此前的投递修复](B_20261219_1541_dingtalk-file-delivery.md)
覆盖了通知成功后的补发，不覆盖通知本身失败。

按关联设计将首个通知异常延后到批末抛出，不吞掉上层失败信号。回归入口为
`tests/unit_tests/channel/test_dingtalk_file.py -k notification_failure`：修改生产代码前
6 例中 5 例失败，只有首次通知直接取消通过；修改后 6 例全部通过。

另用本机 HTTP 服务、固定测试凭据和真实 `DingTalkFileService` 验证两个 PDF。
首个上传返回 400，通知分别返回 200 或 503，其余请求成功。每组使用独立渠道重复 3 次，
检查上传的 multipart 文件名和内容、机器人请求的收件人、消息键与媒体标识，再重投相同请求。

| 通知 | 基线首轮发送第二份 | 候选首轮发送第二份 | 候选返回与重投 |
| --- | --- | --- | --- |
| 200 | 3/3 | 3/3 | 正常返回，重投只发送第一份 |
| 503 | 0/3 | 3/3 | 仍抛通知异常，重投只发送第一份 |

仅证明本地请求与处理顺序，不代表真实平台送达。修改通知传输、异常分类或成功记录时应复查。
