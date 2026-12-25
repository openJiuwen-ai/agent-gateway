---
id: F_20261225_1214_message-handler-background-task-ownership
title: MessageHandler 统一持有并收尾后台任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/message_handler/join_exit_handlers.py
  - tests/unit_tests/gateway/test_join_validation.py
  - tests/unit_tests/gateway/test_message_handler_stop_clears_session_caches.py
  - tests/unit_tests/gateway/test_persistent_feishu_transport.py
  - tests/unit_tests/gateway/test_message_trace_pipeline.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
designs: []
design_note: 仅统一既有 MessageHandler 内部后台任务的所有权，不改变外部接口、任务语义或数据形态，无需独立设计。
---

# MessageHandler 统一持有并收尾后台任务

## 关联依据

- 设计：无独立设计；本次是单模块生命周期修正。
- spec：无对应模块 spec。
- 日期：2026-12-25。
- 实际实施范围：把通知、会话切换、群检查、结果投递、团队忙态释放、并发非流式请求和 `/join` 历史推送统一登记到
  `MessageHandler._fire_and_forget_tasks`，并在停机时取消、等待和清空。

## 决策

`MessageHandler` 通过 `spawn_background_task()` 与 `_track_background_task()` 作为后台任务唯一入口：
创建任务后立即保留强引用，完成时移除；任务集合按需创建，兼容未执行构造函数的测试替身和恢复路径。
已有专门取消表的流任务、延迟取消任务、非流式聊天任务仍由各自表管理。
`stop_forwarding()` 在停止入站和 AgentServer 中断之后先取消统一集合中的任务并等待退出；其他任务类的取消清理完成后再次
drain，确保清理阶段新建的后台任务也被收尾，再清空会话取消与团队暂停索引。

原先 `/join` 历史推送直接 `create_task`，其他若干入口只维护局部集合或完全不保留；任务可能在停机后继续发送通知、
写 AgentServer 或访问已清理的单例状态。统一入口消除这些分散的任务事实来源，并让停机阶段成为唯一收尾方。

拒绝方案：为每类通知分别增加集合会继续复制登记、done callback 和停机清理；把这些任务改成同步等待会改变命令回执与
历史推送的解耦语义。统一持有只改变生命周期，不改变任务内容或调用返回时机。

## 与设计的偏差

无。

## 检视意见处理（GitCode !1314）

| 意见 | 复核结论 | 处理 |
| --- | --- | --- |
| 团队忙态释放与群检查入口缺少 `_fire_and_forget_tasks`，测试仍引用已删除的局部任务集合 | 在候选 `6968f3a07` 复核为已修复：`_track_background_task()` 与 `_drain_background_tasks()` 均以 `getattr` 按需建集合，两处 `object.__new__` 测试替身已改用 `_fire_and_forget_tasks`，定向回归 116 passed | 无代码改动 |
| 停机清空同族取消索引时遗漏 `_session_cancel_deferred`，重启后可能重放上一轮被延迟的消息 | 成立：drain 取消 flush 后 `_running` 守卫阻止重排，残留队列无人持有 | `stop_forwarding()` 在同族索引处补 `self._session_cancel_deferred.clear()`，新增 `test_stop_forwarding_clears_deferred_session_cancel_messages`（修复前该用例失败） |
| “停机不重排 flush” 用例恒真 | 成立：未登记 `_session_cancel_waiters` 时 finally 分支不可达，`assert_not_awaited` 又用在同步调用上 | 登记 waiter、改用 `MagicMock` + `assert_not_called`，并加“运行中会重排”的正对照；临时去掉 `_running` 守卫后该用例失败 |
| `JoinExitHandlers` 文档串未列出宿主依赖 `spawn_background_task` | 成立 | 文档串宿主能力清单补 `spawn_background_task` |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25；新增任务收尾与 `/join` 入口 | 工作区候选；Windows、Python 3.14 | 新增两条定向用例 | 2 passed | 无 |
| 2026-12-25；命令、取消、追踪和停机（含清理阶段新建任务及取消后不重排刷新任务） | 工作区候选；Windows、Python 3.14 | `pytest test_join_validation.py test_message_handler_stop_clears_session_caches.py test_session_cancel_forward_loop.py test_message_trace_pipeline.py --no-cov` | 64 passed | 无 |
| 2026-12-25；演进、模式、审查指令与 Web 模式 | 工作区候选；Windows、Python 3.14 | `pytest test_message_handler_evolution.py test_message_handler_mode.py test_message_handler_review_prompt.py test_message_handler_security_review_language.py test_message_handler_security_review_prompt.py test_web_mode_forwarding.py --no-cov` | 154 passed | 无 |
| 2026-12-25；流取消、会话输入与 IM 输入 | 工作区候选；Windows、Python 3.14 | `pytest test_message_handler_stream_cancel.py test_session_input_forwarding.py test_im_session_input.py --no-cov` | 209 passed | 无 |
| 2026-12-25；流终态既有回归 | 工作区候选；Windows、Python 3.14 | `pytest test_issue_5448_zombie_stream_terminal_frame.py test_message_handler_evolution.py --no-cov` | 103 passed，4 failed | 4 项均在基线 Web handler 导入时缺少 `openjiuwen.core.extension.conflicts`，未进入本次差异 |
| 2026-12-25；CI 失败用例与任务所有权回归 | 工作区候选；Windows、Python 3.14 | `pytest test_join_validation.py test_message_handler_stop_clears_session_caches.py test_message_trace_pipeline.py test_persistent_feishu_transport.py extensions/test_runtime_state_lifecycle.py --no-cov` | 116 passed | 无 |
| 2026-12-25；检视意见处理后的定向回归（停机、会话取消、追踪、飞书推送、运行态） | 工作区候选；Windows、Python 3.14 | `pytest test_join_validation.py test_message_handler_stop_clears_session_caches.py test_session_cancel_forward_loop.py test_message_trace_pipeline.py test_persistent_feishu_transport.py extensions/test_runtime_state_lifecycle.py --no-cov` | 122 passed | 无 |
| 2026-12-25；检视意见处理后的命令、模式、审查指令、流取消与输入回归 | 工作区候选；Windows、Python 3.14 | `pytest test_message_handler_evolution.py test_message_handler_mode.py test_message_handler_review_prompt.py test_message_handler_security_review_language.py test_message_handler_security_review_prompt.py test_web_mode_forwarding.py test_message_handler_stream_cancel.py test_session_input_forwarding.py test_im_session_input.py --no-cov` | 363 passed | 无 |
| 2026-12-25；两条新增/修正用例的反向验证 | 工作区候选；Windows、Python 3.14 | 修复前运行新增的停机清空用例；临时移除 `_flush_session_cancel_deferred` 的 `_running` 守卫后运行不重排用例 | 1 failed、1 failed（均为预期失败，验证后已恢复） | 无 |

### 可见行为、副作用与证据有效范围

正常请求和命令的返回时机不变。唯一新增的可见副作用在停机：原先脱离所有者的任务会被取消，停机返回前等待其退出，
避免清理后继续发送消息或访问 AgentServer。测试使用真实 `MessageHandler.stop_forwarding()`、真实会话取消与任务集合，
AgentServer、通知渠道和远程依赖按既有测试替身隔离。候选任务集合或停机顺序变化后需要重验。
停机新增清空 `_session_cancel_deferred`：被 drain 取消的 flush 不再排空队列，残留的延迟消息若保留，
单例重启后同一会话的第一条消息会把上一轮消息重放出去，与停机清空其他会话级缓存的约束一致。

## 验证结论

- 已证明范围：后台任务纳入统一持有；停机取消并等待，且清理阶段新建的任务也会收尾；`/join` 历史推送经过宿主入口；
  停机清空被延迟的同会话消息，重启后不再重放；被取消的 flush 停机后不重排；相关命令、取消、追踪和流终态未回归。
- 未覆盖或未通过的承诺：4 个既有流终态用例受上游模块缺失阻断，未验证它们的完整 Web 注册路径。
- 可支持的交付判断：本次任务所有权与停机收尾调整满足验收；上述 4 项属于基线环境缺口。

### 覆盖与资料同步

已盘点 `MessageHandler` 中全部未专门归属的 `create_task` 入口、`JoinExitHandlers` 的独立创建点及停机收尾顺序。
保留另有取消表的任务不动；没有修改外部接口、E2A 协议、消息格式或重试语义。同步本 feature 与索引。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 4 个流终态用例缺少上游模块 | 基线环境依赖缺口，不在本次范围 | 相关逻辑未被本次修改；需完整依赖环境验证 | 安装匹配的 openjiuwen 版本后重跑该测试文件 |
