---
id: F_20261228_2040_feishu-reply-ack
title: 飞书渠道持有并在停机时排空数字分身回执
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/feishu]
files: [agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py, tests/unit_tests/channel/test_feishu_reply_ack.py]
designs: []
design_note: 飞书渠道内部的回执任务管理，沿用主回复和回执路由，不调整跨模块契约。
---

# 飞书渠道持有并在停机时排空数字分身回执

2026-12-28，Refs #121。[故障记录](../bugfix/channel_manager/B_20261228_2040_feishu-reply-ack.md)列出停机和重启时序。
本项维护主回复之后的两种一次性回执。[群进度提示](F_20261225_1320_feishu-progress-stop-ownership.md)
仍按请求取消，飞书卡片终态继续遵守 [S_01_processing-status-dedup](../specs/message_handler/S_01_processing-status-dedup.md)。

## 决策

`send()` 进入时保留本次运行的集合引用。主回复发送完成且集合未替换时，`_schedule_reply_ack`
优先选择追问确认，否则只给符合条件且不同于主目标的原群发送简短确认。回执在后台执行，
按任务登记强引用，完成回调从原集合移除，不阻塞主回复或扫描其他渠道。

`stop()` 在首次等待前摘下集合并禁止登记，取消并等待其中任务，再继续已有的卡片和连接清理。
重新启动时创建新集合，使旧回复即便晚于重新启动也无法登记回执。未用全局集合或复用群进度提示的延时去重逻辑。
没有改变入站事件确认、自动反应、持久化回调或 SDK 线程的生命周期。

## 回归与限制

Windows，Python 3.14.0，`PYTHONUTF8=1`，基线 `f932addf4`。最初 5 项用例在原实现上均失败：
4 项观察到未取消或迟到调度，1 项因缺少任务集合失败。候选又补充同群和定时任务不发回执的用例，7 项均通过。
执行 `python -m pytest --no-cov -q -o log_cli=false -rs`，选取 `tests/unit_tests` 下全部 `test_*feishu*.py`，
以及 `channel/test_group_ack.py`、`channel/test_im_group_progress.py`、`gateway/test_optional_channels_lifecycle.py`：
317 项通过，1 项工作区符号链接校验因 Windows 权限跳过。依赖守卫含测试对照 `c7d7af183` 无新增。

未连接真实飞书或模型；同步调用已在线程执行时不能撤回。修改回执分支、渠道重启或发送实现后需重验。
