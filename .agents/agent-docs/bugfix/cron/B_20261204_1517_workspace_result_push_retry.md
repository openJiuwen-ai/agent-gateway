---
id: B_20261204_1517_workspace_result_push_retry
title: workspace 归属查询失败后重试推送定时任务结果
type: B
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/cron]
files: [agent_gateway/cron/scheduler.py, tests/unit_tests/gateway/test_cron_scheduler.py]
designs: []
design_note: 修复既有 workspace 归属过滤中的漏推，沿用当前调度队列，无独立设计。
---

# workspace 归属查询失败后重试推送定时任务结果

开启一体机 workspace 归属过滤时，任务已执行完，但在处理 `push_update` 时查不到归属，用户可能收不到结果。调度器在查询前就已弹出事件，原逻辑把查询失败和明确不属于本机都当成跳过，因此队列里不再有这次推送。

现在，查询失败且结果尚待推送时，调度器按原 `job_id`、`run_id` 把推送事件延后 30 秒。确认归属后，沿用原有的任务存在性和已推送检查。重试只在当前进程内有效；不会重跑任务，也不由其他节点接管。见[归属规约](../../specs/agentos/S_01_workspace_placement.md)。

回归用例 `test_pending_result_survives_ownership_outage` 连续模拟两次查询失败：恢复后归本机只推一次，归其他节点或任务已删除均不推。修复前三种情形均因队列为空而失败。`test_unknown_ownership_does_not_start_or_queue_a_run` 另验证归属未知时到点和手动触发都不会发起执行。
