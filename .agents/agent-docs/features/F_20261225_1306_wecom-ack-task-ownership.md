---
id: F_20261225_1306_wecom-ack-task-ownership
title: WeCom 数字分身回执任务所有权
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/wecom]
files: [agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py, tests/unit_tests/channel/test_wecom_ack_task_ownership.py]
designs: []
design_note: 单渠道内的生命周期归属修复，沿用既有回执语义，不涉及跨模块契约或方案选择，因此无需独立设计。
---

# WeCom 数字分身回执任务所有权

## 关联依据

- 规约：[WeCom 数字分身回执生命周期规约](../specs/channel_manager/S_01_wecom-ack-lifecycle.md)。
- 日期：2026-12-25。
- 实际实施范围：WeCom 追问确认和跨群确认任务由 channel 持有，并在停止时排空。

## 背景与决策

主回复发送完成后，WeCom 用 `asyncio.create_task()` 异步发送追问确认或跨群确认。任务经网络发送且没有强引用，channel 也不知道它们仍在运行；回收或通道停止时，用户可见的确认可能丢失。

两类回执现在统一经 `_spawn_ack_task()` 登记在 `_ack_tasks`，完成后自行移除。`stop()` 在取消群进度提示后排空回执集合，先拒绝新任务，再取消并等待现有任务。停止闸门关闭时，新协程在创建前显式关闭，避免泄漏未等待协程警告。

没有把回执留在逐请求局部变量：主回复路径无法在返回后继续承担所有权。没有只保存引用而不在停止时处理：仍运行的回执会跨越 channel 生命周期并继续访问已断开的客户端。没有复用群进度 tracker：回执是一次性确认，进度提示带延迟、去重和按 request 取消语义，生命周期规则不同。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/channel/test_wecom_ack_task_ownership.py --no-cov -q` | 2 项失败：缺少 `_spawn_ack_task` 所有权接口 | 无 |
| 2026-12-25 / WeCom 与共享回执回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/channel/test_wecom_ack_task_ownership.py tests/unit_tests/channel/test_group_ack.py tests/unit_tests/channel/test_wecom_file.py tests/unit_tests/channel/test_im_group_progress.py --no-cov -q` | 通过 69 项 | 使用测试客户端与事件，不经过真实企业微信服务 |
| 2026-12-25 / 依赖守卫与差异检查 | 同一候选 | `python scripts/check_no_jiuwenswarm_import.py`；`git diff --check` | 守卫报告既有基线 6 处，无新增；差异检查通过 | 无 |

新增三条回归分别证明任务在完成前持续被 channel 持有、停止排空会取消并等待任务、停止闸门会拒绝新任务。原有回执内容、WeCom 文件与群进度回归保持通过。

## 验证结论与遗留

- 已证明：回执任务不会在发送主流程返回后失去所有权；停止时不会继续运行或再接收新任务；既有共享回执与进度提示行为未回归。
- 未覆盖：未对真实企业微信网络进行端到端发送；没有为单次回执设置额外超时。
- 已知遗留：若平台发送实现忽略取消并永久阻塞，`stop()` 会保持等待。协议客户端仍负责为自己的网络调用设置超时。
