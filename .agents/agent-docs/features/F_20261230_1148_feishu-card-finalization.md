---
id: F_20261230_1148_feishu-card-finalization
title: 飞书已发送的流式卡片由会话统一收尾
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/feishu]
files:
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_streaming_card.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/gateway/test_feishu_streaming_card.py
  - tests/unit_tests/channel/test_feishu_duplicate_terminal.py
designs: [D-20261230-1139-feishu-card-finalization]
---

# 飞书已发送的流式卡片由会话统一收尾

2026-12-30，Refs #121。按 [D-20261230-1139-feishu-card-finalization](../designs/active/D-20261230-1139-feishu-card-finalization/design.md)
实施。补充[终态回落抑制 §4.4](../specs/message_handler/S_01_processing-status-dedup.md)，
不改变[群进度提示](F_20261225_1320_feishu-progress-stop-ownership.md)及[回执](F_20261228_2040_feishu-reply-ack.md)的归属。

## 决策与边界

用一个任务取代 `_closing`、`_closed` 两个布尔状态。首次 `finalize` 固定合并后的正文，调用者共享结果；
后来的不同快照不能覆盖它，也不能据此报告另一份正文发送成功。先等刷新再写最终正文，空内容仍跳过更新。
任一写入失败以空摘要尝试关闭，保留写入错误。新增量替换失败刷新时取回原异常，诊断只记类型。

每个渠道只保留本实例尚在执行的收尾任务。等候者取消直接向上传播，已有请求可能继续完成，停机等待这些任务。
每张结束的卡增加一个任务，成功路径没有新增平台请求；写失败多一次关闭尝试，可能延长普通失败回落的等待。
不在增量上调度收尾，不持渠道锁等待关闭。没有改变客户端超时或重试策略。
终态清表核对会话身份，成功登记还需确认同键没有新卡。与设计无目标偏差。

## 验证与限制

Windows / Python 3.14.0 / pytest 9.1.1，`ce4c8f871` 与本项差异。
用 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf` 执行，以下范围有重叠：

- V1 至 V3：在干净主仓以 `-c pytest.ini --rootdir=. --import-mode=importlib` 加载候选两份测试，
  当时 18 项中 9 项失败。候选再加在途刷新时取消的用例，19 项全过，验证刷新、最终写入和关闭的序号为 1、2、3。
  真实发送入口模拟平台的四组请求对照见[故障记录](../bugfix/channel_manager/B_20261230_1148_feishu-card-finalization.md)。
- V4：`tests/unit_tests` 下全部 `test_*feishu*.py` 及 `test_group_ack.py`、`test_im_group_progress.py`、
  `test_channel_dispatch_contracts.py`、`test_message_handler_processing_status.py`、`test_optional_channels_lifecycle.py`，
  381 通过，`test_feishu_workspace_files.py` 一项因 Windows 缺少符号链接权限跳过。含测试的反向依赖守卫相对主仓新增 0。

未运行全仓、真实飞书或 AgentServer。平台失败、强制停止或网络请求不返回时不保证远端关闭；
未覆盖发卡前取消或停机中持续新开卡。调整扇出超时、群聊过滤、卡片序号或渠道停止顺序时须重验。
