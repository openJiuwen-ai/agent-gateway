---
id: B_20261215_1553_parallel-swarmflow-round
title: 同一轮并行运行的 SwarmFlow 工作流提前结束会话
type: B
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/common, agent_gateway/cron]
files: [agent_gateway/common/cron_team_completion.py, agent_gateway/cron/scheduler.py, tests/unit_tests/common/test_cron_team_completion.py, tests/unit_tests/gateway/test_cron_scheduler.py]
designs: []
design_note: 在已有轮次完成判定中区分并行工作流，沿用现有事件协议。
---

# 同一轮并行运行的 SwarmFlow 工作流提前结束会话

本文档归档在主模块 `cron` 下。修复同时涉及 `cron` 的定时任务调度和 `common` 的共享轮次完成判定，因此两个模块的索引都指向本文档。

[JiuwenSwarm #8019](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8019)：同一轮内先启动祝福和幻灯片两个工作流。祝福完成后，队长的第一条 `chat.final` 触发了 `chat.processing_status(is_processing=False, is_complete=True)`，幻灯片还在生成，Web 已停止显示运行状态。定时任务也会把第一条回复当作最终报告。

原判定只记录本轮有过工作流完成和随后收到队长回复。现在按 `workflow.id` 记录状态，工作流状态变化或新工作开始时取消上次回复的结束资格。仍有运行中的工作流、独立团队任务、忙碌成员或队长工具调用时，回复不能结束轮次。带 `workflow_run_id` 的任务和成员是工作流的展示镜像，不能在工作流暂停时重复阻塞收尾。显式 `team.completed` 清除残留工作状态。

在 Gateway `86a1358ea` 和 JiuwenSwarm `3151c16078` 上用 Python 3.11 回放。修复前，`test_team_stream_waits_for_parallel_workflow_summary` 只得到祝福，`test_interactive_round_stays_active_until_parallel_workflows_and_summary_finish` 在幻灯片的下一条进度之前收到空闲通知。修复后，调度器返回两项工作的总结，交互轮收到最后的总结后只释放一次。状态测试还覆盖暂停恢复、失败、停止和分片结束。

跨仓验证在 JiuwenSwarm 隔离环境执行 `uv pip install --no-deps -e ../agent-gateway`，再用 `.venv/bin/python -m pytest --asyncio-mode=auto` 运行上述交互回归。正式更新依赖后须在锁定版本上复验。此次未连接真实模型或浏览器。

检视回放还发现两个遗漏。跨轮恢复的独立任务可能只发出 `team.task.started` 或 `team.task.claimed`，现在两者都登记任务并取消旧总结的结束资格。调度器原本在超时时仅检查是否有过工作流完成，流耗尽时则直接使用已有文本。现在这两条路径和正常收尾共用在途工作判定：仍有工作时标记失败并取消剩余执行；工作已结束但缺少队长总结时保留原有结果兜底。

在 `ee61055ef` 上补测恢复任务、超时和提前断流，修复前 6 例失败；修复后 Gateway 轮次与调度器测试 215 例通过，JiuwenSwarm 轮次、团队交互和 Web 定时任务取消测试 353 例通过。用 `TeamMonitorHandler` 和 `TeamManager` 分别回放两类恢复事件，均在任务结束且收到新总结后只通知一次空闲。

复检发现，已关闭的独立任务收到重放的 started / claimed 后可能重新阻塞轮次。现在按轮记住终态任务 ID，重放不会撤销队长总结，新一轮仍可登记恢复任务。工作流只按非空 ID 跟踪，兼容 cancelled / canceled；空状态和未知进度不清除正在运行的工作流。没有 ID 的完成事件仍可提供结果，但不能替其他工作流收尾。

以 `8e968de6d` 为基线，补测普通轮次的两种分片标记、异常清理、空 ID、取消、成员退出忙碌、任务终态和重放，以及工作已完成但没有队长总结时的正常流耗尽。修复后 Gateway 轮次与调度器测试通过 238 例，JiuwenSwarm 轮次、团队交互、迟到终态和 Web 定时任务取消测试通过 370 例。原版和修复版的调度器测试退出时均观察到 Redis 发布队列跨事件循环异常。
