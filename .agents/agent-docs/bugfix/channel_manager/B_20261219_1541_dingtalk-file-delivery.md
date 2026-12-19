---
id: B_20261219_1541_dingtalk-file-delivery
title: 钉钉兜底文件复用原消息的投递上下文
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms/dingtalk
files:
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - tests/unit_tests/channel/test_dingtalk_file.py
  - tests/unit_tests/gateway/test_dingtalk_workspace_file_detection.py
designs: []
design_note: 在钉钉渠道内部恢复已有的兜底发送流程，沿用原有文件消息协议和上传开关。
---

# 钉钉兜底文件投递

2026-12-19，Refs #121。在 `1c2f9934d` 上，允许发送文件且 `chat.final`
提到了尚未发送的工作区文件时，文本发出后 `_send_fallback_files` 重新构造
`Message`，遗漏 `params`、`timestamp` 和 `ok`，在上传前抛出 `TypeError`。
对照仓库指定的 agent-protocol `3d70ab8a`，这三个字段均为必填项。原测试仅
覆盖文件已发送时提前返回的分支，未经过消息构造。

## 决策

`chat.file`、`chat.media` 从负载提取路径，`chat.final` 传入检测出的路径。
收件人、会话和请求 ID 均从原消息读取。显式空路径列表表示没有兜底文件。
不补造第二个事件，避免再次复制消息字段和维护两份去重逻辑。

发送入口检查文件是否存在和当前请求是否已成功发送；有待发送文件时才获取
凭据，等待后再查一次成功记录。成功才登记，失败按原逻辑通知用户，后续
重试可以补发。保留请求记录回收策略。未为同时开始上传的请求提供互斥。

## 回归

Windows、Python 3.14、agent-core `c08d6f8a`。私聊、群聊和部分失败重试
三个新增用例在基线因上述 `TypeError` 失败。修复后运行 `python -m pytest
--no-cov`，选择 `tests/unit_tests` 下 `*dingtalk*.py` 及
`test_im_telemetry_events.py`：197 项通过，2 项因 Windows 文件名和符号链接
创建权限限制跳过。

通过 `DingTalkChannel.send` 先发送显式文件，再重复投递包含该文件和新图片的
最终回复。模拟上传和 HTTP，核对发送顺序、私聊用户和群会话，两份文件各上传
一次。另覆盖路径别名、等待凭据时其他投递成功、部分失败后只重试失败文件。
未连接真实钉钉服务。候选文件检测的优化见 !1043，本修复可独立应用。

补充验证：`chat.media` 发出的音频在同一请求中不会兜底重发，另一个请求
仍可发送；关闭上传后只发送最终文本。以上同一组测试共 199 项通过、2 项跳过。

!1044 首轮 CI（`a5f012a60`）中两个文件相关测试文件的 18 项均通过。
唯一失败项是 `test_retired_sandbox_exhausts_after_age_budget`。该用例将
起点回拨 601 秒，而该次 CI 事件循环时间约为 334 秒，负起点会被路由重置。
本地将事件循环时钟起点设为 334 秒，在 `1c2f9934d` 和 `a5f012a60` 均复现
同一断言失败；使用本机默认时钟单独运行时均通过。
