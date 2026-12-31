---
id: F_20261230_1628_wecom-batch-retirement
title: 企业微信数字分身合并任务随渠道停止
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom, channel_manager/im_platforms]
files: [agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py, agent_gateway/channel_manager/im_platforms/inbound_dispatch.py, tests/unit_tests/channel/test_wecom_batch_retirement.py, tests/unit_tests/gateway/test_optional_channels_lifecycle.py]
designs: [D-20261230-1622-wecom-batch-retirement]
---

# 企业微信数字分身合并任务随渠道停止

## 决策与边界

落实[方案 A](../designs/active/D-20261230-1622-wecom-batch-retirement/design.md)，无方向偏差。
这是[入站批次](../specs/channel_manager/S_10_wecom-batch-retirement.md)的独立决策，不替代群回执清理。
实例以任务为键记录交付资格，窗口仍只按会话与发送者归并。公共分发不读取渠道状态，
只在准入后执行可选同步检查，使扩展忽略取消时两种出口都能拒绝过期投递。
关闭时不强制补发，避免把旧绑定下的消息交给新绑定。已执行的外部副作用不可撤销。

检视时用可控的断开等待复现了提前清理流引用的副作用：已交付私聊的终帧未调用 `reply_stream`。
将流清理移至断开之后，原流收到一次结束帧，未改走 `send_message`。未交付批次仍在停止开始时撤销。

额外成本为每个延迟任务登记、领取和移除时的常数次字典操作；停止遍历该实例尚未结束的任务，
对被取消任务合计等候最多 1 秒。正常分发未新增 I/O，其他渠道仅多一次空值判断。未测线上延迟。

## 验证

2026-12-30，Windows、Python 3.14.0、pytest 9.1.1，基线 `2616fd3d5` 及其本项工作树。

| 入口 | 结果 |
| --- | --- |
| [基线复现](../bugfix/channel_manager/B_20261230_1628_wecom-batch-retirement.md)与新回归 | 首批 9 个场景基线 4 失败、5 通过。候选含新增超时、重入与终帧场景共 12 个通过，覆盖换绑、私聊恢复、晚到回调、已交付业务和会话隔离 |
| `python -m pytest --no-cov`：`tests/unit_tests` 下 `test_*wecom*`、`test_im*`、`test_*inbound*`、`test_*channel_manager*`、群回执、渠道分发契约、可选渠道生命周期、协议运行时导入契约 | 675 通过，含上述 12 个 |
| `tests/unit_tests/channel` 下飞书、钉钉、Slack、Telegram、微信、小艺专项 | 229 通过，飞书符号链接用例因 WinError 1314 跳过 1 个 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` 对照既有基线 | 基线外新增 0 处 |

本机 `wecom-aibot-sdk` 1.0.8 离线对照：替换底层连接、配置和存储，以事件控制窗口；
执行真实 `WSClient.emit`、事件任务调度与 `disconnect`，分别在停机前和断开后送入一条消息。
基线停止返回时计时器仍存活，释放两个窗口后收到两条；候选停止时计时器已结束，迟到事件未创建窗口，收到零条。
这不是企业微信服务端或 AgentServer 联调。中英文渠道说明已同步。SDK 调度、停止顺序或分发交接点变化时需重验。
