---
id: F_20261222_1635_wecom-media-download
title: 企业微信按媒体类型处理附件下载
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/wecom]
files:
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_file_service.py
  - tests/unit_tests/channel/test_attachment_persist.py
  - tests/unit_tests/channel/test_wecom_file.py
designs: []
design_note: 仅调整企微内部的媒体下载流程，按文件服务约定传递媒体类型，保留现有落盘目录。
---

# 企业微信按媒体类型处理附件下载

2026-12-22，Refs #121、!1146。`WecomChannel._run_client` 已按 SDK 事件区分图片、文件、语音和视频。
四个入口向 `_handle_media_message` 传入一个 `_MediaType`，由它确定消息体键和中文名称。
下载时 `file_category` 直接复用 `body_key`，
图文混排中的图片也使用子消息类型 `image`。

帧中有请求 ID 或消息 ID 时，下载直接使用该 ID。缺少 ID 时，下载前缀默认复用 `body_key`，
不再单独配置 `id_prefix`。图片保留 `img`：改用 `image` 会改变落盘文件名，SDK 未返回原名时还会改变附件展示名。
转发消息的 ID 仍由 `_send_file_message_to_handler` 独立生成，缺少 ID 时使用 `wecom` 前缀。

只有文件消息需要将帧中的 `filename` 传给 `WecomFileService.download_file`，无需额外开关。
缺少该字段时沿用 `unknown_file`，显式空值不替换。提示文案使用帧中的文件名，附件展示名仍优先使用
SDK 返回的文件名。下载返回空结果时转发失败提示，落盘抛出 `AttachmentPersistError` 时只回复重试提示。

四类媒体共用一处提示格式。只有文件消息添加文件名，只有下载返回空结果时追加“下载失败”。
下载结束后再拼出最终提示，避免同时构造成功和失败两份文案。`content` 和 `query` 使用同一提示。

## 媒体类型与落盘目录

原先把目录名 `images`、`files` 当作媒体类型，导致普通文件跳过 `file_category == "file"` 的命名分支。
现在附件元数据使用 `image`、`file`、`voice`、`video`，普通文件落盘时保留清理后的原名。
`WecomFileService` 仅在调用落盘钩子时将 `image`、`file` 映射到 `images`、`files`，语音和视频目录不变。

## 验证

- Windows、Python 3.14，按仓库锁定版本加载 agent-core 和 agent-protocol 源码。用 `python -m pytest --no-cov`
  运行 `tests/unit_tests/channel/` 下的 `test_wecom_file.py`、`test_attachment_persist.py`、
  `test_im_file_names.py` 和 `test_im_inbound_allow_and_dedup.py`，首轮检视修改前 42 项通过，修改后 50 项通过。
- 首轮提交 `b0bd4a272` 对照重构前的 `dc550dbe4`，固定时间并模拟文件服务，在四个入口组合不同帧、下载结果、下载开关及请求 ID，
  512 个场景的下载参数、消息、回复、日志和异常均一致。
- 用模拟 SDK 和落盘钩子调用实际注册的回调，经过真实 `WecomFileService`，6 次转发和 1 次落盘失败回复符合预期。
  未连接真实企微或 AgentServer。
- 修正媒体类型和普通文件命名后，新增图片、图文混排、文件、语音、视频 5 个回归用例，上述四个测试文件共 55 项通过。
- 模拟 SDK 和 E2A 响应，对这 5 类消息分别传入 4 MiB 和 4 MiB 加 1 字节的附件。10 个场景均通过，
  验证了 `IM_FILE_PERSIST` 的目录参数、`FILE_UPLOAD_CHUNK` 的路径与分块重组，以及转发的附件类型和名称。
- 移除 `id_prefix` 后，补充空 `msgid` 的图片用例，核对落盘名、展示名和转发 ID，四个测试文件共 56 项通过。
  用模拟 SDK 和落盘钩子回放实际注册的回调，组合 5 类消息、7 种 ID 来源或缺省情况和 SDK 是否返回文件名，
  70 个场景的落盘参数、转发消息 ID、参数和元数据均与 `b1f3a8a1c` 一致。
- 统一提示后，四个测试文件共 60 项通过。四类媒体均断言成功和失败时的文案及附件字段；
  无 ID 图片的用例分别固定通道时间和文件服务时间，区分下载 ID `img_120000` 与落盘名 `img_120000_123000.bin`。
  在模拟 SDK 连接期间回放注册的回调，组合四类媒体、四种文件名输入、有无消息 ID 及四种下载或落盘结果，
  128 个场景的落盘参数、96 次消息转发和 32 次重试回复均与 `7f3b1d673` 一致。
