---
id: F_20261230_1451_feishu-upload-receipt
title: 飞书上传按打开的文件校验大小并返回回执
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/feishu]
files: [agent_gateway/channel_manager/im_platforms/feishu/feishu_file_service.py, tests/unit_tests/channel/test_feishu_upload.py]
designs: [D-20261230-1442-feishu-upload-receipt]
---

# 飞书上传按打开的文件校验大小并返回回执

## 决策与实施

2026-12-30，按 [D-20261230-1442-feishu-upload-receipt](../designs/active/D-20261230-1442-feishu-upload-receipt/design.md)
实施方案 A，无设计偏差。沿用共享文件请求构造，新增的是上传大小的归属决定。
当前约束见 [S_07](../specs/channel_manager/S_07_feishu-upload-receipt.md)，
漏发和错误大小见 [故障记录](../bugfix/channel_manager/B_20261230_1451_feishu-upload-receipt.md)。

`FeishuFileService` 将两种 SDK 请求共用的打开、限额检查、调用和关闭收在一次执行器任务中。
普通文件和图片回退不再各自按路径查询大小。回退会重新打开，不能套用前一次检查结果；
保留协程决定是否回退，取消等待图片响应不会启动文件上传。
正常每次尝试仍为一次调度、一次打开，不新增整文件副本；超限时现在也需要调度、打开和关闭。
`FeishuChannel` 的路径存在检查、去重记录、目标解析、消息重试及持久投递入口均未调整。

## 验证

Windows、Python 3.14.0、pytest 9.1.1、lark-oapi 1.7.5。比较 `ddbbcbc54`
与同基线 `codex/feishu-upload-receipt-20261230` 工作树，复用锁定依赖。

- V1 至 V4：`python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests` 中
  `test_*feishu*.py`，另含 `channel/test_attachment_persist.py`、
  `gateway/test_channel_dispatch_contracts.py`、`gateway/test_optional_channels_lifecycle.py`。
  基线 311 通过，候选 322 通过；各跳过 1 项工作区符号链接测试（Windows 1314）。
  请求构造使用 SDK，替身控制响应及清理时机。取消用事件暂停图片请求，再放行并观察关闭。
- V1：另用真实 SDK 对接本机 HTTP 服务，模拟令牌、图片拒绝、文件及消息成功响应。
  从 `send` 发送带二进制内容的 `figure.png`，对照第二次关闭时保留或立即删除文件。
  两版两组各 3 次，服务端均收到一致的图片和文件内容、文件名、`stream` 类型。
  保留时两版各 3 次创建消息；删除时基线 0 次、候选 3 次。检查了 `chat_id`、
  `receive_id`、`file` 消息和响应原键。该探针只用于本地验证，不是平台送达证明。
- `scripts/check_no_jiuwenswarm_import.py --include-tests` 对照已有基线无新增。

未跑全仓、线上飞书、AgentServer 和企业集群。未测试并发原地改写或特殊设备。
SDK、路径选择、上传回退、取消或消息构造变化时重验对应场景。
