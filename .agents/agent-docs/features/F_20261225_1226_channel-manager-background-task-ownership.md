---
id: F_20261225_1226_channel-manager-background-task-ownership
title: ChannelManager 统一持有并收尾回调任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/channel_manager.py
  - tests/unit_tests/gateway/test_channel_manager_background_tasks.py
designs: []
design_note: 仅统一 ChannelManager 内既有入站消息和连接事件回调的任务所有权，不改变回调内容或对外协议，无需独立设计。
---

# ChannelManager 统一持有并收尾回调任务

## 关联依据

- 设计：无独立设计；本次是渠道管理层生命周期修正。
- spec：无对应模块 spec。
- 日期：2026-12-25。
- 实际实施范围：`ChannelManager` 创建入站消息处理与连接事件回调任务时统一保留强引用，并在 `stop_dispatch()` 中停止接收新回调、取消并等待已有任务；`start_dispatch()` 恢复回调接收。

## 决策

`ChannelManager._spawn_background_task()` 是入站消息和连接事件回调的统一创建入口。任务登记到
`_background_tasks`，完成后移除；`stop_dispatch()` 先设置回调停止标志，再取消派发循环和回调任务并等待退出。
停止后的入站消息或连接事件在调用回调前直接返回，不创建或调度任务；后续 `start_dispatch()` 清除停止标志。

基线中 `_on_channel_message()` 和 `report_channel_event()` 都直接 `asyncio.create_task()`，没有强引用，
`stop_dispatch()` 也不等待它们。任务可能在垃圾回收时被销毁，或在停机清理后继续调用 `MessageHandler`、
连接事件订阅者。统一入口把创建、登记、停机门控和收尾放在同一所有者中。

拒绝方案：分别给入站消息和事件回调维护两个集合，会继续复制创建、完成回调和停机收尾；改为同步等待会改变
渠道回调和连接事件上报的异步边界。统一持有只调整生命周期，不改变处理内容或触发时机。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25；入站与事件任务收尾、停机门控、重启恢复 | 工作区候选；Windows、Python 3.14 | `pytest test_channel_manager_background_tasks.py --no-cov` | 2 passed | 无 |
| 2026-12-25；渠道运行时、配置、路由与文件 fan-out | 工作区候选；Windows、Python 3.14 | `pytest test_channel_runtime.py test_channel_manager_config.py test_channel_manager_app_routing.py test_channel_manager_file_fanout.py --no-cov` | 43 passed | 无 |
| 2026-12-25；消息追踪、持久投递、Web 模式与凭据网络契约 | 工作区候选；Windows、Python 3.14 | `pytest test_message_trace_pipeline.py test_persistent_feishu_transport.py test_web_mode_forwarding.py test_credential_network_contract.py --no-cov` | 93 passed | 无 |
| 2026-12-25；可选渠道生命周期 | 工作区候选；Windows、Python 3.14 | `pytest test_optional_channels_lifecycle.py --no-cov` | 94 passed，1 failed | `test_dingtalk_sdk_start_failure_marks_runtime_failed` 在干净基线 `10d65190b` 同条件复现，失败为启动异常后 runtime 仍为 `RUNNING` |
| 2026-12-25；反向依赖守卫 | 工作区候选；Windows、Python 3.14 | `python scripts/check_no_jiuwenswarm_import.py` | 基线既有 6 处 | 本次无新增 |

### 可见行为、副作用与证据有效范围

正常回调仍以异步任务执行，内容与触发顺序不变。可见差异在停机边界：停机后不再接受新的入站消息处理或
连接事件回调任务；停机返回前等待已经创建的任务退出。测试使用真实 `ChannelManager` 注册、任务集合与
`stop_dispatch()`/`start_dispatch()`，消息处理器和订阅回调以受控协程替代。候选回调入口、停止门控或重启语义
变化后需要重验。

## 验证结论

- 已证明范围：入站消息和连接事件回调由 `ChannelManager` 统一持有；停机取消并等待；停止后拒绝新任务；
  重启后恢复；相关渠道注册、派发、追踪和网络契约未回归。
- 未覆盖或未通过的承诺：可选渠道生命周期中的 DingTalk 启动失败状态问题属于基线既有失败，不在本次范围。
- 可支持的交付判断：回调任务所有权与停机收尾调整满足验收。

### 覆盖与资料同步

已盘点 `ChannelManager` 内全部 `create_task` 入口：出站派发循环保留专用字段，入站消息与连接事件回调改由统一集合
持有。没有修改渠道协议、回调载荷或消息路由语义。同步本 feature 与索引。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| DingTalk 启动异常后 runtime 状态仍为 `RUNNING` | 干净基线上的独立生命周期缺陷 | 与本次回调任务所有权无关 | 另行修复后重跑 `test_dingtalk_sdk_start_failure_marks_runtime_failed` |
