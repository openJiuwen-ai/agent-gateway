---
id: F_20261222_1635_wecom-media-download
title: 企业微信按媒体类型处理附件下载
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/wecom]
files:
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py
  - tests/unit_tests/channel/test_wecom_file.py
designs: []
design_note: 仅合并企微内部的媒体下载流程，保持消息和附件契约不变。
---

# 企业微信按媒体类型处理附件下载

2026-12-22，Refs #121、!1146。`WecomChannel._run_client` 已按 SDK 事件区分图片、文件、语音和视频。
四个入口向 `_handle_media_message` 传入一个 `_MediaType`，由它确定消息体键、中文名称、
缺少请求 ID 时的前缀和落盘目录。保留 `image` 对应的 `img` 前缀及 `images` 目录等既有差异，
避免调用者独立拼装四个参数。图文混排仍走原流程。

只有文件消息需要将帧中的 `filename` 传给 `WecomFileService.download_file`，无需额外开关。
缺少该字段时沿用 `unknown_file`，显式空值不替换。提示文案使用帧中的文件名，附件展示名仍优先使用
SDK 返回的文件名。下载返回空结果时转发失败提示，落盘抛出 `AttachmentPersistError` 时只回复重试提示。

## 验证

- Windows、Python 3.14，按仓库锁定版本加载 agent-core 和 agent-protocol 源码。用 `python -m pytest --no-cov`
  运行 `tests/unit_tests/channel/` 下的 `test_wecom_file.py`、`test_attachment_persist.py`、
  `test_im_file_names.py` 和 `test_im_inbound_allow_and_dedup.py`，检视修改前 42 项通过，修改后 50 项通过。
- 对照重构前的 `dc550dbe4`，固定时间并模拟文件服务，在四个入口组合不同帧、下载结果、下载开关及请求 ID，
  512 个场景的下载参数、消息、回复、日志和异常均一致。
- 用模拟 SDK 和落盘钩子调用实际注册的回调，经过真实 `WecomFileService`，6 次转发和 1 次落盘失败回复符合预期。
  未连接真实企微或 AgentServer。
