---
id: F_20261225_1320_feishu-progress-stop-ownership
title: Feishu 群进度提示停机收尾
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/feishu]
files: [agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py, tests/unit_tests/channel/test_im_group_progress.py]
designs: []
design_note: 单个 channel 调用既有共享 tracker 收尾接口，不改变 tracker 契约或跨模块设计，因此无需独立设计。
---

# Feishu 群进度提示停机收尾

## 关联依据

- 日期：2026-12-25。
- 实际实施范围：`FeishuChannel.stop()` 取消并清空由共享 `GroupProgressTracker` 持有的延迟提示任务。

## 背景与决策

Feishu 收到处理状态事件后，会把“仍在处理”的提示延迟交给 `GroupProgressTracker`。该 tracker 已持有任务并提供 `cancel_all()`，WeCom 停机也调用同一接口；Feishu 的 `stop()` 遗漏了这一步。停机后延迟任务仍可能触发，向已经停止的 channel 发送平台请求。

Feishu 现在在清空流状态后调用 `_group_progress.cancel_all()`。继续由持有 tracker 的 channel 决定何时收尾，不把 channel 生命周期写进共享 tracker：tracker 也用于单元测试和不同平台，它只负责单个 tracker 实例的任务取消，不知道外部启动/停止状态。

没有只清空字典：那会丢失任务引用并让延迟协程继续执行。没有等待提示发送完成：停机路径要取消未来副作用，而不是先向平台发出已过期的进度提示。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/channel/test_im_group_progress.py::test_feishu_stop_cancels_pending_progress_hints --no-cov -q` | 失败：Feishu 停止后提示任务仍为 pending | 无 |
| 2026-12-25 / 共享进度提示回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/channel/test_im_group_progress.py --no-cov -q` | 通过 36 项 | 使用模拟平台发送接口，不连接真实飞书服务 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |

新增回归证明 Feishu 停止后 tracker 不再保留任务，原延迟任务收到取消，发送接口未被调用。共享 tracker 与 WeCom 既有收尾用例同时保持通过。

## 验证结论与遗留

- 已证明：Feishu 停机不会继续派发尚未触发的群进度提示；共享 tracker 行为未被改变。
- 未覆盖：未连接真实飞书平台验证停机竞态；如果提示已开始执行平台发送，仍由发送客户端自身的取消和超时规则处理。
- 已知遗留：无。
