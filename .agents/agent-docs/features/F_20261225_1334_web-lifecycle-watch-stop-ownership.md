---
id: F_20261225_1334_web-lifecycle-watch-stop-ownership
title: Web 与 TUI 生命周期轮询停机归属
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web, routing]
files: [agent_gateway/channel_manager/web/lifecycle_handlers.py, agent_gateway/channel_manager/web/web_connect.py, agent_gateway/routing/protocol_runtime.py, tests/unit_tests/gateway/test_lifecycle_handlers.py, tests/unit_tests/gateway/test_gateway_listener_lifecycle.py]
designs: []
design_note: 在现有共享生命周期注册器上补齐任务收尾，并由仅有的两个宿主调用；不新增公共协议、持久化形态或方案取舍，因此无需独立设计。
---

# Web 与 TUI 生命周期轮询停机归属

## 关联依据

- 日期：2026-12-25。
- 检视意见：GitCode !1325 行评论——收尾的无界 `gather` 改为带超时的等待，超时记录 warning 后继续停机。
- 实际实施范围：`register_lifecycle_handlers()` 持有并停止轮询任务；`WebChannel.stop()` 与 `ProtocolRuntime.stop()` 等待该内部钩子。

## 背景与决策

Web 与 TUI 共用 `register_lifecycle_handlers()`。该注册器按用户/租户范围创建 `web-lifecycle-events` 任务，并且为了确认已接受的 Session 删除，设计上允许在全部客户端断开后继续轮询最多 5 分钟。原 channel 停机只关闭连接和清空会话，没有收尾这些注册器持有的任务；`stop()` 返回后仍可能继续向 AgentServer 查询，任务引用要等超时或自然退出才释放。

注册器现在向实际 channel 暴露内部 `stop_lifecycle_watches()`：取消所有仍存活的轮询并等待（上限 5 秒，超时记录 warning），随后清除任务上下文与待删除记录。该函数可重复调用。`WebChannel.stop()` 在关闭客户端和清空投递队列后调用；`ProtocolRuntime.stop()` 在关闭客户端并 drain 绑定钩子后调用，避免关闭窗口内再保留这些外部调用。

没有把轮询任务上移到 `common` 或新建全局任务管理器：任务状态与“待删除可跨断连继续确认”的规则仍由 `lifecycle_handlers` 私有闭包维护，channel 只负责在退出时调用它。没有改变单次断连语义：仍有客户端或待确认删除时，运行期 watcher 继续按原规则工作，只有 channel 真正停止才取消。

检视后的加固：`stop_lifecycle_watches()` 取消轮询后用 `asyncio.wait(tasks, timeout=_LIFECYCLE_WATCH_STOP_TIMEOUT_SECONDS)`
（5 秒）等待，超时记录 warning（未结束任务名称）并继续清除任务上下文与待删除记录，两个宿主的 `stop()` 不再被不响应取消的
轮询挂死；已结束任务仍用 `gather(..., return_exceptions=True)` 取走异常，避免 "Task exception was never retrieved"。

拒绝方案（检视后）：保留无界 `gather`——任一不响应取消的轮询会让 `WebChannel.stop()` / `ProtocolRuntime.stop()` 永久挂起；
用 `shield` 包裹收尾——会吞掉外部取消，超时后也无法按意见继续停机。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_lifecycle_handlers.py::test_lifecycle_watchers_stop_cancels_and_drains_tasks tests/unit_tests/gateway/test_gateway_listener_lifecycle.py::test_web_stop_waits_for_lifecycle_watchers tests/unit_tests/gateway/test_gateway_listener_lifecycle.py::test_protocol_runtime_stop_waits_for_lifecycle_watchers --no-cov -q` | 3 项失败：注册器无收尾钩子，两个 channel 的 `stop()` 均未等待它 | 无 |
| 2026-12-25 / 生命周期注册器回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_lifecycle_handlers.py --no-cov -q` | 通过 91 项 | 使用模拟 AgentServer RPC，不连接真实服务 |
| 2026-12-25 / channel 停启与 listener 回归 | 同一候选 | `python -m pytest tests/unit_tests/gateway/test_gateway_listener_lifecycle.py --no-cov -q` | 通过 35 项 | 扩展装配日志因环境缺少 `openjiuwen.core.extension.conflicts` 报错，但扩展能力回退且本文件用例通过；未验证真实扩展启用场景 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |
| 2026-12-25 / PR !1325 检视意见修复 | 同一候选（`codex/lifecycle-watch-stop-ownership`） | 两个宿主用例改为经 `register_lifecycle_handlers()` 真实注册钩子后启动阻塞轮询（`u1`、`u2` 两个 scope），再调用真实 `channel.stop()` / `server.stop()`；`python -m pytest tests/unit_tests/gateway/test_gateway_listener_lifecycle.py tests/unit_tests/gateway/test_lifecycle_handlers.py --no-cov -q -o log_cli=false` | 126 passed；断言阻塞轮询在 `stop()` 返回前已取消 | TUI 用例按生产路由在注册前给宿主安装 route-local `channel_id`；`clients_for_user` 用测试桩提供连接，未建立真实 WebSocket |
| 2026-12-25 / 检视意见修复反向对照 | 基线 `1389f8c49`（PR 基线生产代码）+ 修复后的测试文件 | 同上两条宿主用例 | 2 failed：注册器未挂收尾钩子、`stop()` 不等待，轮询在 `stop()` 返回后仍阻塞 | 无 |
| 2026-12-25 / 收尾超时上界 | 同一候选（含检视加固），Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_lifecycle_handlers.py::test_lifecycle_watchers_stop_cancels_and_drains_tasks tests/unit_tests/gateway/test_lifecycle_handlers.py::test_lifecycle_watchers_stop_gives_up_on_watcher_that_ignores_cancellation --no-cov -q` | 2 passed；忽略取消的轮询在 0.05s 上限后留 warning 并继续收尾 | 无 |
| 2026-12-25 / 两个文件回归 | 同一候选（含检视加固） | `python -m pytest tests/unit_tests/gateway/test_lifecycle_handlers.py tests/unit_tests/gateway/test_gateway_listener_lifecycle.py --no-cov -q` | 127 passed | 无 |
| 2026-12-25 / 无修复对照 | `lifecycle_handlers.py` 回退到 MR head `e37b81be2` | `python -m pytest tests/unit_tests/gateway/test_lifecycle_handlers.py::test_lifecycle_watchers_stop_gives_up_on_watcher_that_ignores_cancellation --no-cov -q` | 1 failed（`assert returned_in_time`），6.30s 正常退出 | 证明新用例能检出问题且不会挂住 teardown |
| 2026-12-25 / 加固后复跑反向依赖守卫 | 同一候选（含检视加固） | `python scripts/check_no_jiuwenswarm_import.py` | 基线既有 6 处 | 无新增 |

新增回归证明：阻塞中的生命周期 RPC 会在收尾时收到取消并结束；收尾可重复调用；Web 与 TUI 两个宿主在经 `register_lifecycle_handlers()` 真实注册后都会等待收尾完成再返回。原先两个宿主用例由测试手工注入 `stop_lifecycle_watches`，只能证明 `stop()` 会等待已存在的同名属性；按 PR !1325 检视意见改为真实注册链路，并在基线生产代码上验证两条用例均失败。原有删除确认、租户隔离、客户端投递、web 停启和 listener 释放用例保持通过。

## 验证结论与遗留

- 已证明：channel 真正停机时，共享注册器持有的生命周期轮询会被取消并等待退出，不再在 `stop()` 返回后继续查询 AgentServer。
- 已证明（检视加固）：收尾等待有界（5 秒），超时记录 warning 并继续清除任务上下文；不响应取消的轮询不会挂住两个宿主的 `stop()`。
- 未覆盖：未连接真实 AgentServer 验证停机时正进行删除确认的端到端恢复；该情况下停机选择取消确认，重启后的恢复仍由既有生命周期查询承担。
- 遗留：超时后未结束的轮询任务已从 `watchers` 移除，只运行到自然结束或被外部取消；再次调用 `stop_lifecycle_watches()` 不会收尾它。
- 既有限制：当前环境缺少扩展依赖 `openjiuwen.core.extension.conflicts`，完整扩展启用路径未在本轮验证。
