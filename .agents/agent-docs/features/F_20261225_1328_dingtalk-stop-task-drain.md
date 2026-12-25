---
id: F_20261225_1328_dingtalk-stop-task-drain
title: 钉钉停机等待后台任务结束
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py]
designs: []
design_note: 单个 channel 调整既有后台任务集合的停机等待顺序，不改变任务契约或跨模块设计，因此无需独立设计。
---

# 钉钉停机等待后台任务结束

## 关联依据

- 日期：2026-12-25。
- 实际实施范围：`DingTalkChannel.stop()` 在关闭 SDK、WebSocket 和 HTTP 依赖前取消并等待 `_background_tasks` 中的任务结束。

## 背景与决策

钉钉普通消息和 JM 持久化入站回调都由 `DingTalkChannel._background_tasks` 持有。原停机路径先关闭 SDK、WebSocket 与 HTTP 客户端，最后才调用任务 `cancel()` 并立即清空集合，没有等待取消传播。`stop()` 返回时协程仍可能处于 cancelling；回调还可能因为 HTTP 先被关闭而吃到资源拆除错误。

现在在取消 SDK 流任务后，先对已持有的后台任务发送取消并 `gather` 到全部结束，再关闭 WebSocket、SDK 客户端和 HTTP 客户端。异常使用 `return_exceptions=True` 收口，停机不因单个后台任务失败而改变既有 best-effort 语义。继续复用原任务集合，没有增加任务管理器、公共接口或跨渠道抽象。

没有等待任务自然完成：入站回调可能执行长时 AgentServer 请求，停机需要取消并收回这些已属于当前 channel 的工作。没有仅清空集合：那只会丢失引用，无法证明协程已经退出。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_persistent_dingtalk_transport.py -k test_stop_drains_owned_background_tasks_before_closing_http --no-cov -q` | 失败：`stop()` 返回时任务仍为 cancelling | 无 |
| 2026-12-25 / 持久化钉钉传输回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_persistent_dingtalk_transport.py --no-cov -q` | 通过 51 项 | 使用模拟 SDK 与 HTTP，不连接真实钉钉服务 |
| 2026-12-25 / 钉钉文件路径回归 | 同一候选 | `python -m pytest tests/unit_tests/channel/test_dingtalk_file.py --no-cov -q` | 通过 57 项 | 不连接真实钉钉服务 |
| 2026-12-25 / 入站去重回归 | 同一候选 | `python -m pytest tests/unit_tests/channel/test_im_inbound_allow_and_dedup.py -k dingtalk --no-cov -q` | 通过 1 项 | 仅覆盖本次筛选的钉钉用例 |
| 2026-12-25 / 可选渠道装配回归 | 同一候选 | `python -m pytest tests/unit_tests/gateway/test_optional_channels_lifecycle.py -k dingtalk --no-cov -q` | 9 项通过，1 项失败 | `test_dingtalk_sdk_start_failure_marks_runtime_failed` 断言启动失败后 runtime 为 RUNNING；相同命令在独立基线 worktree 同样失败，非本次引入 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |

新增回归阻塞一个由 channel 持有的持久化回调，记录 HTTP 关闭时回调是否已经收到取消，并在 `stop()` 返回后检查任务已完成。修复前任务仍为 cancelling；修复后任务完成、HTTP 在取消传播后关闭且任务集合为空。

## 验证结论与遗留

- 已证明：钉钉停机会在关闭依赖前取消并等待自身持有的入站任务，`stop()` 返回后不再残留本轮任务引用。
- 未覆盖：未连接真实钉钉 Stream 服务验证远端断连与回调重投时序；SDK 自身流任务的 5 秒取消上限保持原实现。
- 既有问题：可选渠道生命周期测试存在任务完成但 runtime 状态未转为 FAILED 的基线竞态；本轮未扩大范围修复。
