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
- 检视意见：GitCode !1315 行评论与代码审查——P2 停机收尾无时间上界；P3 收尾未置于 `try/finally`、停机丢弃入站消息无日志、`coro.close()` 对非协程 awaitable 的假设。
- 实际实施范围：`ChannelManager` 创建入站消息处理与连接事件回调任务时统一保留强引用，并在 `stop_dispatch()` 中停止接收新回调、取消并等待已有任务（等待设时间上界）；`start_dispatch()` 恢复回调接收。

## 决策

`ChannelManager._spawn_background_task()` 是入站消息和连接事件回调的统一创建入口。任务登记到
`_background_tasks`，完成后移除；`stop_dispatch()` 先设置回调停止标志，再取消派发循环和回调任务并等待退出。
停止后的入站消息或连接事件在调用回调前直接返回，不创建或调度任务；后续 `start_dispatch()` 清除停止标志。

基线中 `_on_channel_message()` 和 `report_channel_event()` 都直接 `asyncio.create_task()`，没有强引用，
`stop_dispatch()` 也不等待它们。任务可能在垃圾回收时被销毁，或在停机清理后继续调用 `MessageHandler`、
连接事件订阅者。统一入口把创建、登记、停机门控和收尾放在同一所有者中。

拒绝方案：分别给入站消息和事件回调维护两个集合，会继续复制创建、完成回调和停机收尾；改为同步等待会改变
渠道回调和连接事件上报的异步边界。统一持有只调整生命周期，不改变处理内容或触发时机。

检视后的加固（同一次特性内的修订，不改变回调内容与对外协议）：

- 停机收尾有界：`_drain_background_tasks()` 用 `asyncio.wait(tasks, timeout=_BACKGROUND_TASK_DRAIN_TIMEOUT_SECONDS)`
  （5 秒）替代无界 `gather`。超时记录 warning（未结束任务数与名称）并让 `stop_dispatch()` 继续返回；未结束任务
  保留登记，强引用不丢，下次停机再次取消并等待。已结束任务仍用 `gather(..., return_exceptions=True)` 取走异常，
  避免 "Task exception was never retrieved"。
- 收尾不被跳过：`stop_dispatch()` 的派发任务取消、回调 drain 与 `release_queued_message_traces` 置于
  `try/finally`（drain 与 trace 释放之间再嵌一层 `finally`）。派发任务异常结束或停机协程被取消时，回调收尾与
  trace 释放仍执行；`_dispatch_task` 在 `finally` 中清空，异常结束后仍可重新 `start_dispatch()`。
- 停机丢弃留痕：`_on_channel_message()` 停机门控丢弃入站消息记 info（`id`、`channel_id`），
  `report_channel_event()` 丢弃连接事件记 debug。
- 停止路径不假设协程：`_spawn_background_task()` 仅对 `inspect.iscoroutine()` 的对象调用 `close()`，
  非协程 awaitable 直接丢弃引用（事件订阅契约只保证 `Awaitable[None]`）。入口门控保留为统一入口自身的不变量，
  调用方门控只是避免创建协程与事件对象的短路。

拒绝方案（检视后）：用 `wait_for`/`shield` 包裹整个 drain——超时后无法继续持有未结束任务的强引用，`shield`
还会吞掉外部取消；超时后把未结束任务移出 `_background_tasks`——会丢强引用，回到基线“任务可能被 GC 销毁”；
删除入口门控只保留调用方门控——入口不再自洽，未来新增调用方容易漏掉停机门控；改用 `asyncio.ensure_future`
支持任意 awaitable——会改变基线对非协程 awaitable 的既有行为（`create_task` 抛 `TypeError`），超出本次范围。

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
| 2026-12-25；停机超时上界、派发任务异常后收尾、停机丢弃日志、非协程 awaitable 拒绝 | 工作区候选（含检视加固）；Windows、Python 3.14 | `pytest test_channel_manager_background_tasks.py --no-cov` | 6 passed | 无 |
| 2026-12-25；加固后回归（新用例 + 渠道运行时、配置、路由、fan-out + 消息追踪、持久投递、Web、凭据契约） | 工作区候选（含检视加固）；Windows、Python 3.14 | `pytest test_channel_manager_background_tasks.py test_channel_runtime.py test_channel_manager_config.py test_channel_manager_app_routing.py test_channel_manager_file_fanout.py test_message_trace_pipeline.py test_persistent_feishu_transport.py test_web_mode_forwarding.py test_credential_network_contract.py --no-cov` | 142 passed | 无 |
| 2026-12-25；无修复对照（`channel_manager.py` 回退到 MR head `96aead81f`） | MR head；Windows、Python 3.14 | `pytest test_channel_manager_background_tasks.py --no-cov` | 4 failed，2 passed | 失败项为超时上界、派发异常收尾、非协程 awaitable、丢弃日志各 1，证明新用例能检出问题 |
| 2026-12-25；加固后复跑反向依赖守卫 | 工作区候选（含检视加固）；Windows、Python 3.14 | `python scripts/check_no_jiuwenswarm_import.py` | 基线既有 6 处 | 无新增；`<unknown>:374` SyntaxWarning 在 MR head 同样存在 |
| 2026-12-25；广域网关目录回归（排除 `extensions_v2` 采集错误） | 工作区候选（含检视加固）；Windows、Python 3.14 | `pytest tests/unit_tests/gateway --ignore=tests/unit_tests/gateway/extensions_v2 --no-cov` | 328 failed，5427 passed，28 skipped，2 errors | 失败集中在 web 绑定、子进程编码、插件恢复包、企业迁移等；抽 4 个失败文件在回退 `channel_manager.py` 后结果一致（20 failed，43 passed，2 errors），属本工作区环境与分支落后导致的既有失败 |

### 可见行为、副作用与证据有效范围

正常回调仍以异步任务执行，内容与触发顺序不变。可见差异在停机边界：停机后不再接受新的入站消息处理或
连接事件回调任务（丢弃时留日志）；停机返回前取消并等待已创建的任务，等待上限 5 秒，超时记录 warning、
保留未结束任务的登记后继续停机。测试使用真实 `ChannelManager` 注册、任务集合与
`stop_dispatch()`/`start_dispatch()`，消息处理器和订阅回调以受控协程替代；不响应取消的回调用例在失败路径
显式放行并恢复取消语义，保证不挂住 teardown。候选回调入口、停止门控、收尾上界或重启语义变化后需要重验。

## 验证结论

- 已证明范围：入站消息和连接事件回调由 `ChannelManager` 统一持有；停机取消并等待且等待有界；派发任务异常
  结束时收尾与 trace 释放仍执行；停止后拒绝新任务并留日志；重启后恢复；相关渠道注册、派发、追踪和网络契约未回归。
- 未覆盖或未通过的承诺：可选渠道生命周期中的 DingTalk 启动失败状态问题属于基线既有失败，不在本次范围。
- 可支持的交付判断：回调任务所有权与停机收尾调整满足验收。

### 覆盖与资料同步

已盘点 `ChannelManager` 内全部 `create_task` 入口：出站派发循环保留专用字段，入站消息与连接事件回调改由统一集合
持有。没有修改渠道协议、回调载荷或消息路由语义。同步本 feature 与索引。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| DingTalk 启动异常后 runtime 状态仍为 `RUNNING` | 干净基线上的独立生命周期缺陷 | 与本次回调任务所有权无关 | 另行修复后重跑 `test_dingtalk_sdk_start_failure_marks_runtime_failed` |
| 事件订阅回调返回非协程 awaitable 时，运行期仍由 `asyncio.create_task` 抛 `TypeError` | 基线既有行为，本次只修停止路径的 `close()` 假设 | 运行期行为不变 | 若要支持任意 awaitable，需评估 `ensure_future` 下 Future 的登记、命名与取消语义 |
| 停机超时后未结束的回调任务不会被强制结束，只保留登记 | 有界等待的取舍：避免停机挂死优先于强杀外部回调 | 极端情况下回调可能在停机返回后继续运行；下次 `stop_dispatch()` 会再次取消并等待 | 若外部订阅者需要强制终止，需在订阅契约上另定超时或隔离策略 |
