---
id: S_11_wecom-upload-preparation
title: 企微出站文件准备与连接归属规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom]
files:
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_file_service.py
---

# 企微出站文件准备与连接归属规约

最近一次修订日期：2026-12-30。适用于 `WecomChannel.send` 的 `chat.file`、`chat.media`。
见[实施依据](../../features/F_20261230_1646_wecom-upload-preparation.md)与
[故障记录](../../bugfix/channel_manager/B_20261230_1646_wecom-upload-preparation.md)。

## 内部协作约束

- I-1：文件服务在事件循环外检查、打开、读取并关闭普通文件。跟随原有链接语义，
  核对打开前后文件身份、长度和实读长度。单文件上限为 52,428,800 字节（SDK 1.0.8
  的 100 个 512 KiB 分片），与下载设置无关。超过上限不打开；读取最多比预检长度多一个字节。
  空文件仍交 SDK。检查失败、读取失败、缺素材标识或上传异常返回 `None`。
- I-2：每批固定原客户端与文件服务。通道在处理每项和发送素材前检查两者仍是当前对象、
  不在停机、客户端已连接且 `send_file_allowed` 有效。`upload_file` 的可选关键字参数
  `can_upload` 由通道传入，在读取后、进入 SDK 前于原事件循环执行同一检查。
  失效即不开始下一步。取消向上传播；已开始的线程读取仍负责关闭，不在后台上传。
- I-3：按输入顺序发送，接收者优先级为 `wecom_chat_id`、会话 ID、消息 ID。
  仅 `send_media_message` 正常返回才记录该请求的原路径。单项失败不阻止有效批次的其余项，
  不自动重试。内存记录超过 100 个请求时淘汰最早 50 个，执行于本批首次等待前。

不保证同长度原地改写的一致快照、跨请求幂等、在途 SDK 操作撤销或终端已读。
同一 SDK 实例的内部重连不等于客户端更换。回归入口：`tests/unit_tests/channel/test_wecom_upload.py`。
