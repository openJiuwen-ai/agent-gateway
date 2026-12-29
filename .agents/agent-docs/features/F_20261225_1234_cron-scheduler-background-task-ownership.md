---
id: F_20261225_1234_cron-scheduler-background-task-ownership
title: CronScheduler 统一持有并收尾辅助任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [cron]
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 仅统一 CronScheduler 内既有辅助异步任务的所有权和停机收尾，不改变调度、执行或持久化契约，无需独立设计。
---

# CronScheduler 统一持有并收尾辅助任务

## 关联依据

- 设计：无独立设计；本次是定时调度器生命周期修正。
- spec：无对应模块 spec。
- 日期：2026-12-25。
- 实际实施范围：权限占位 Redis 写入/清理、审批续跑通知、活跃会话清理和幽灵任务中断统一由
  `CronSchedulerService._background_tasks` 持有；`stop()` 停止接收新辅助任务，并取消、等待已有任务。

## 决策

`CronSchedulerService._spawn_background_task()` 是辅助后台任务的统一创建入口。任务创建后登记到
`_background_tasks`，完成时移除；任务集合和停止标记按需读取初始值，兼容未执行构造函数的测试替身和恢复路径。
`stop()` 设置停止标志后取消调度循环和监听任务，再 drain 辅助任务，
之后才关闭存储。`start()` 清除停止标志；停机后的权限占位或通知入口不会创建新任务。

基线中这些异步副作用直接 `create_task` 或 `loop.create_task`：没有强引用，也没有统一收尾。它们可能在垃圾回收时
被销毁，或在存储已经关闭、调度器已经退出后继续写 Redis、更新活跃会话或发送 Web 通知。统一入口把这些副作用的
创建、登记、停机门控和等待放在同一所有者中。

检视意见要求 drain 不能无界等待：`_drain_background_tasks()` 改为单趟取消后用
`asyncio.wait(pending_tasks, timeout=_BACKGROUND_DRAIN_TIMEOUT_SECONDS)`（5.0 秒）等待，超时只告警并清空集合，
随后继续关闭存储与外部连接。等待上限取 5 秒与检视意见给出的口径一致；一个不响应取消的副作用不再把整个停机挂住。
超时的任务仍由事件循环持有并在完成后自然退出，只是不再阻塞停机返回。

拒绝方案：为权限占位、审批通知、会话清理和幽灵取消分别维护集合，会继续复制创建和收尾代码；把这些操作改为同步等待
会改变调度、审批续跑和 reload 的返回时机。统一持有只改变生命周期，不改变调度事件、任务执行和持久化格式。
同样拒绝"超时后继续循环重试等待"：停机路径需要确定的返回时间，重试只会把不响应取消的副作用重新变成无限等待。

## 与设计的偏差

无。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25；完整定时调度器、辅助任务收尾与停机门控 | 工作区候选；Windows、Python 3.14 | `pytest test_cron_scheduler.py --no-cov` | 231 passed | 无 |
| 2026-12-25；安全关闭、live bus 与认领保留 | 工作区候选；Windows、Python 3.14 | `pytest test_cron_safe_aclose.py test_cron_live_bus.py test_cron_claimed_run_retention.py --no-cov` | 36 passed | 无 |
| 2026-12-25；反向依赖守卫 | 工作区候选；Windows、Python 3.14 | `python scripts/check_no_jiuwenswarm_import.py` | 基线既有 6 处 | 本次无新增 |
| 2026-12-25；CI 失败用例与辅助任务收尾回归 | 工作区候选；Windows、Python 3.14 | `pytest test_cron_scheduler.py test_message_handler_stream_cancel.py --no-cov` | 363 passed | 无 |
| 2026-12-25；检视修复后的完整定时调度器（含新增的取消不响应回归） | 检视修复候选；Windows、Python 3.14 | `pytest test_cron_scheduler.py --no-cov` | 232 passed | 无 |
| 2026-12-25；检视修复后的安全关闭、live bus 与认领保留 | 检视修复候选；Windows、Python 3.14 | `pytest test_cron_safe_aclose.py test_cron_live_bus.py test_cron_claimed_run_retention.py --no-cov` | 36 passed | 无 |
| 2026-12-25；drain 超时反向对照 | 检视修复候选 vs PR head；Windows、Python 3.14 | 临时用例断言忽略取消的辅助任务会让 `stop()` 超时；分别在 PR head 与修复候选上执行 | PR head 命中超时（停机挂住），修复候选未超时（继续关闭存储并告警） | 临时用例不保留 |

### 可见行为、副作用与证据有效范围

正常调度、审批续跑、权限占位写入与清理、Web 通知和幽灵任务中断仍保持原有内容与异步触发方式。
可见差异在停机边界：停机后的辅助入口不再创建任务；停机返回前等待已经创建的辅助任务退出，并在关闭存储前完成。
等待上限为 5 秒：超时任务记 `warning` 后不再阻塞，存储关闭与后续收尾照常执行。
测试使用真实 `CronSchedulerService`、任务集合与 `stop()`，AgentServer、消息处理器和 Redis 依赖使用现有测试替身。
辅助任务入口、停机顺序或存储关闭时序变化后需要重验。

## 验证结论

- 已证明范围：辅助任务纳入统一持有；停机取消并等待；停止后拒绝新任务；权限占位、审批续跑、幽灵清理、
  调度器重启与完整定时任务行为未回归；忽略取消的辅助任务不会阻塞停机。
- 未覆盖或未通过的承诺：无。
- 可支持的交付判断：辅助任务所有权与停机收尾调整满足验收。

### 覆盖与资料同步

已盘点 `CronSchedulerService` 内全部 `create_task` 入口：调度主循环、存储监听循环和单次运行任务保留各自专用字段；
其余辅助任务改由统一集合持有。没有修改调度算法、运行状态、存储格式或 AgentServer 协议。同步本 feature 与索引。

## 已知遗留

`stop()` 对调度主循环 `_task` 与监听任务 `_watch_task` 的等待仍无超时上限；检视意见提到的 `_stream_task` 5 秒上限
在本文件不存在，本次只按意见收敛 drain，未扩大到主循环与监听任务的停机等待。
