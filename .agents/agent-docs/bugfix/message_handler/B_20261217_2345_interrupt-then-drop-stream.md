---
id: B_20261217_2345_interrupt-then-drop-stream
title: 取消先拆本地流致 AgentServer 清理失效，中断顺序改为先达后断
type: B
author: yt2026
author_email: yintong3@huawei.com
modules:
  - agent_gateway/message_handler
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_message_handler_evolution.py
designs: []
design_note: 取消顺序缺陷修复，无独立设计文档；移植自 dev-stable 线 !9728 同根因修复。
---

# 取消先拆本地流致 AgentServer 清理失效，中断顺序改为先达后断

## 现象与根因

前端点停后 AgentServer 侧任务无法真正中断：网关取消路径先执行 `cancel_gateway_tasks`
（取消本地流任务）再发送中断。取消本地流任务等于拆掉上游连接，AgentServer 的清理逻辑
随后跑在已被取消的调用任务里，`scheduler.cancel_task` 落不了地，后端输出继续；前端收到
「任务已取消」停流清掉 `currentStreamId` 后 SSE 仍在吐 delta，还会把处理状态拉回并新开
气泡。

线上用户取消入口（`intent=cancel` → `agent_notify="await"` 且 `cancel_gateway_tasks=True`）
此前同样保持"先断流后中断"时序；`fire_and_forget` 分支在当前仓内无生产调用方
（1800/6716/7688 三处调用点均显式传 `await`）。

dev-stable 线同根因修复为 !9728（2026-11-08）；本仓（develop 线网关拆仓形态）此前
保持缺陷形状（cancel 块位于 fire_and_forget 分支之前，`_start_interrupt_task` 仅做
trace 追踪不含顺序修正）。

## 修复与取舍

- `fire_and_forget` 路径改为 `_interrupt_then_drop_local_stream` 复合任务：先等中断
  返回（应答前流任务清理已结束），finally 中再取消本地流任务并广播；`interrupt_result`
  推送放在断流之后的内层 finally。
- 线上取消路径（2026-12-18 检视修订）：`agent_notify="await"` 且
  `cancel_gateway_tasks=True`（即 intent=cancel）改为先发中断请求、响应返回后再执行
  本地流清理——与复合任务同序，但内联等待以维持"命令应答等真实结果"的契约；
  `cancel_gateway_tasks=False` 的内部路径（会话切换预取消、断连清理）行为不变。
- 同步（unary）路径：`cancel_gateway_tasks` 清理块下移到中断请求之后（见上条）。
- trace 保留契约延续：复合任务沿用 `_start_interrupt_task` 的 delivery
  retain/release 模式，后台任务存活期间请求 trace 不提前结束；done 回调对
  非取消失败补记 `task_failed` 与错误日志。
- 复合任务 finally 内各清理步骤相互隔离：任一步失败不跳过其余清理，清理失败时
  `interrupt_result` 以 success=False 上报，不再无条件推 success=True。
- ACP 分支（`_notify_cancelled_acp_prompts`）随取消块一起进入复合任务的 finally，
  保证 fire_and_forget 路径的 ACP 取消通知不丢。
- 备选与否决：不修改 `_start_interrupt_task` 加完成回调参数（会波及既有调用方，
  且 finally 链语义在复合任务内表达更直接）。

## 验证

- `tests/unit_tests/gateway/test_message_handler_evolution.py` 57 passed，含：
  - 既有 `test_fire_and_forget_cancel_publishes_interrupt_result` 改为 gather 后台
    任务后断言（通知改由复合任务发出）；
  - 新增 `test_fire_and_forget_cancel_drops_stream_after_interrupt`：中断挂起期间
    流任务未被取消、SSE 无输出；释放后流任务取消、tracking 移除、interrupt_result
    发出——锁死"先达后断"顺序（响应返回时刻补第二采样点，断言 `[False, False]`）；
  - 新增 `test_await_cancel_keeps_stream_alive_until_interrupt_returns`：线上
    intent=cancel 默认参数路径（await + cancel_gateway_tasks=True）在中断请求返回前
    流任务存活、响应后才拆流并转发结果——锁死生产路径的先达后断顺序；
  - 新增 `test_fire_and_forget_cancel_drops_stream_when_interrupt_fails`：中断请求
    抛错时流任务仍被取消、通知仍以 success=True 发出；
  - 既有 `test_fire_and_forget_cancel_forwards_cancelled_tools` 改 gather 后按新
    顺序断言（tool_result 先于 interrupt_result 出队）。
- 相邻回归：message_handler 相关 6 个测试文件合计 158 passed（evolution 57 / mode 59 /
  cron_push 31 / hook_params 6 / awaiting_completion 3 / processing_status 2）。
- 未执行项：`tests/unit_tests/gateway/` 全目录在本机因存量收集错误
  （`openjiuwen_runtime` 等模块未装入 Windows venv，35 文件 ImportError，与本次改动
  无关）未能整目录跑通；受影响面以 message_handler 文件级全覆盖替代。
