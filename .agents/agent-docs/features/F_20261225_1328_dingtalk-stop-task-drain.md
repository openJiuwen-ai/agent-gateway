---
id: F_20261225_1328_dingtalk-stop-task-drain
title: 钉钉停机等待后台任务结束
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files:
  - agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py
  - tests/unit_tests/gateway/test_persistent_dingtalk_transport.py
  - tests/unit_tests/channel/test_im_inbound_allow_and_dedup.py
designs: []
design_note: 单个 channel 调整既有后台任务集合的停机等待顺序，不改变任务契约或跨模块设计，因此无需独立设计。
---

# 钉钉停机等待后台任务结束

## 关联依据

- 日期：2026-12-25。
- 实际实施范围：`DingTalkChannel.stop()` 在关闭 SDK、WebSocket 和 HTTP 依赖前取消并等待 `_background_tasks` 中的任务结束。

## 背景与决策

钉钉普通消息和 JM 持久化入站回调都由 `DingTalkChannel._background_tasks` 持有。原停机路径先关闭 SDK、WebSocket 与 HTTP 客户端，最后才调用任务 `cancel()` 并立即清空集合，没有等待取消传播。`stop()` 返回时协程仍可能处于 cancelling；回调还可能因为 HTTP 先被关闭而吃到资源拆除错误。

现在在取消 SDK 流任务后，先对已持有的后台任务发送取消并等待它们结束，再关闭 WebSocket、SDK 客户端和 HTTP 客户端。等待与 SDK 流任务共用同一个 5 秒取消上限 `_STOP_CANCEL_TIMEOUT_SECONDS`，用 `asyncio.wait(pending_tasks, timeout=remaining)` 实现；预算耗尽后记录告警、对集合内剩余任务再发一次取消即清空，然后按原顺序关闭依赖。停机不因单个后台任务失败而改变既有 best-effort 语义。继续复用原任务集合，没有增加任务管理器、公共接口或跨渠道抽象。

没有等待任务自然完成：入站回调可能执行长时 AgentServer 请求，停机需要取消并收回这些已属于当前 channel 的工作。没有仅清空集合：那只会丢失引用，无法证明协程已经退出。

## 检视意见处理（GitCode !1324）

| 意见 | 复核结论 | 处理 |
| --- | --- | --- |
| P2：新增 drain 使用无超时的 `await asyncio.gather(...)`，与同函数 `_stream_task` 的 5 秒取消上限不一致 | 成立：宿主回调吞掉 `CancelledError` 或在 `finally` 中继续 await 时 `gather` 永不返回，`stop()` 挂起并连带阻塞 WebSocket、SDK 与 HTTP 关闭 | drain 改为带超时的 `asyncio.wait`，与流任务共用 `_STOP_CANCEL_TIMEOUT_SECONDS`；预算耗尽后告警并继续关闭依赖，不再无限等待 |
| P3：drain 期间新入队的任务不在快照内，`clear()` 只丢弃引用而不取消 | 成立：SDK 回调在 drain 窗口内仍可 `enqueue_persistent_event` / `_create_message_task`，这些任务在 `stop()` 返回后继续运行并访问已关闭的 HTTP 客户端 | drain 改为循环：每轮重新取集合、取消并等待，直到集合为空或预算耗尽；预算耗尽后剩余任务再取消一次再清空 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_persistent_dingtalk_transport.py -k test_stop_drains_owned_background_tasks_before_closing_http --no-cov -q` | 失败：`stop()` 返回时任务仍为 cancelling | 无 |
| 2026-12-25 / 持久化钉钉传输回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_persistent_dingtalk_transport.py --no-cov -q` | 通过 51 项 | 使用模拟 SDK 与 HTTP，不连接真实钉钉服务 |
| 2026-12-25 / 钉钉文件路径回归 | 同一候选 | `python -m pytest tests/unit_tests/channel/test_dingtalk_file.py --no-cov -q` | 通过 57 项 | 不连接真实钉钉服务 |
| 2026-12-25 / 入站去重回归 | 同一候选 | `python -m pytest tests/unit_tests/channel/test_im_inbound_allow_and_dedup.py -k dingtalk --no-cov -q` | 通过 1 项 | 仅覆盖本次筛选的钉钉用例 |
| 2026-12-25 / 可选渠道装配回归 | 同一候选 | `python -m pytest tests/unit_tests/gateway/test_optional_channels_lifecycle.py -k dingtalk --no-cov -q` | 9 项通过，1 项失败 | `test_dingtalk_sdk_start_failure_marks_runtime_failed` 断言启动失败后 runtime 为 RUNNING；相同命令在独立基线 worktree 同样失败，非本次引入 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |
| 2026-12-25 / 检视意见处理后的持久化钉钉传输回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_persistent_dingtalk_transport.py --no-cov -q` | 通过 53 项 | 使用模拟 SDK 与 HTTP，不连接真实钉钉服务 |
| 2026-12-25 / 两条新增用例的反向验证 | 同一候选；源码临时回退到 `00d0ea01c` | `python -m pytest tests/unit_tests/gateway/test_persistent_dingtalk_transport.py -k "ignores_cancellation or scheduled_while_draining" --no-cov -q` | 2 failed，均为预期失败（`stop()` 卡在无界 `gather`；迟到任务未被取消） | 验证后源码已恢复 |
| 2026-12-25 / 钉钉相关回归 | 同一候选 | `python -m pytest tests/unit_tests/channel/test_dingtalk_file.py tests/unit_tests/channel/test_im_inbound_allow_and_dedup.py tests/unit_tests/channel/test_dingtalk_request_id.py tests/unit_tests/channel/test_im_stream_whitespace.py tests/unit_tests/channel/test_im_telemetry_events.py tests/unit_tests/gateway/test_dingtalk_lifecycle_delivery.py tests/unit_tests/gateway/test_dingtalk_workspace_file_detection.py tests/unit_tests/gateway/test_protocol_runtime_import_contract.py --no-cov -q` | 228 项通过，2 项跳过 | 不连接真实钉钉服务 |
| 2026-12-25 / 可选渠道装配回归（复跑） | 同一候选 | `python -m pytest tests/unit_tests/gateway/test_optional_channels_lifecycle.py -k dingtalk --no-cov -q` | 9 项通过，1 项失败 | 失败的 `test_dingtalk_sdk_start_failure_marks_runtime_failed` 在源码回退到 `00d0ea01c` 时同样失败，非本次引入 |

新增回归阻塞一个由 channel 持有的持久化回调，记录 HTTP 关闭时回调是否已经收到取消，并在 `stop()` 返回后检查任务已完成。修复前任务仍为 cancelling；修复后任务完成、HTTP 在取消传播后关闭且任务集合为空。
检视处理再新增两条回归：一条用吞掉 `CancelledError` 的回调证明 `stop()` 在预算内返回并仍关闭 HTTP；一条让首个回调在被取消时再排入一个任务，证明迟到任务在 HTTP 关闭前已被取消并结束。

## 验证结论与遗留

- 已证明：钉钉停机会在关闭依赖前取消并等待自身持有的入站任务，`stop()` 返回后不再残留本轮任务引用。
- 已证明：drain 受 5 秒预算约束，回调拒绝退出时 `stop()` 告警后仍关闭依赖并返回；drain 期间新排入的任务在 HTTP 关闭前已被取消并结束。
- 未覆盖：未连接真实钉钉 Stream 服务验证远端断连与回调重投时序；预算耗尽后残留任务只再发一次取消、不再等待，仍拒绝退出的回调在依赖关闭后的行为取决于宿主。
- 流任务与 drain 共用 `_STOP_CANCEL_TIMEOUT_SECONDS`（5 秒），流任务的取消等待行为不变。
- 既有问题：可选渠道生命周期测试存在任务完成但 runtime 状态未转为 FAILED 的基线竞态；本轮未扩大范围修复。

## 2026-12-26：统一停机集合的登记入口

`stop()` 依赖 `_background_tasks` 枚举普通消息和 JM 回调，但原来普通消息由 SDK 处理器直接修改渠道的私有集合，
JM 路径另写一遍任务创建、登记和完成移除。现在两条路径都由 `DingTalkChannel._spawn_inbound_task` 管理，
处理器不再读写集合。保留原有非阻塞 ACK、停机取消顺序和等待上限。群生命周期事件需等宿主确认，
SDK 连接有独立的 `_stream_task`，两者都不纳入入站后台集合。

2026-12-30 补充：上述回调排空仍独立于 SDK 流。流任务取消与等待上限的实现已由
[钉钉 Stream 任务取消归属](F_20261230_1429_dingtalk-stream-cancel.md) 更新，
不再依赖 `wait_for` 超时触发第二次取消。

在 `0aca99c8d` 与候选上使用相同的 Windows、Python 3.14.0 和锁定依赖（test、enterprise）。
`python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests` 下全部 `*dingtalk*.py`、
`test_im_inbound_allow_and_dedup.py`、`test_im_stream_whitespace.py`、`test_im_telemetry_events.py`、
`test_protocol_runtime_import_contract.py`，基线 289 项、候选 290 项通过，均因 Windows 文件名和符号链接限制跳过 2 项。
另跑 `test_optional_channels_lifecycle.py -k dingtalk`，两版均 9 项通过、仅上述 SDK 启动失败状态断言失败。

去重与停机用例均从 `DingTalkHandler.process` 进入，在原实现及候选上通过。重投同一消息只处理一次，正常结束后集合为空；
普通和 JM 回调阻塞时均先返回成功 ACK，停机时均在 HTTP 关闭前收到取消，任务最终为已取消状态。未连接真实钉钉服务。

## 2026-12-30：停止期间改为拒绝新工作

[SDK 回调停机准入](F_20261230_1409_dingtalk-callback-retirement.md) 局部替代上述反复扫描新增任务的策略：
先关闭本轮注册的入口，再对已登记任务做一次有界等待。原有任务归属、取消超时及关闭依赖的顺序继续适用。
新旧处理器的准入与回执边界见 [当前规约](../specs/channel_manager/S_05_dingtalk-callback-retirement.md)。
