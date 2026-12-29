---
id: F_20261223_1302_cron-pending-wake-index
title: Cron 按运行标识查重待执行的唤醒事件
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 仅优化调度器进程内的待执行事件查重，调度与持久化契约不变。
---

# Cron 按运行标识查重待执行的唤醒事件

2026-12-23，Refs #121。此决策独立于[认领回收](F_20261221_1007_cron-claim-expiry.md)，
不改变[工作区归属和补发约束](../specs/agentos/S_01_workspace_placement.md)。

## 决策

重载、立即运行和后续排期共用 `_schedule_event`。逐次遍历事件堆查重使批量排入不同运行的成本呈平方增长。
以 `run_id` 索引堆中已有的 `wake`，查重平均常数时间，额外空间与待唤醒运行数成正比。
引用原事件以保留首次排期和重复日志时间，不将 `push`、`push_update` 或已消费的运行纳入去重。
新事件与重载保留的事件共用入堆入口；重载按原顺序和序号重建索引，批量移除和实际出堆时同步清理。
不使用认领表或按任务去重，同一任务不同运行可以同时排队，个人版也需要排队查重。

## 验证

Windows / 仓库 `.venv` Python 3.14，`PYTHONPATH` 指向锁定源码 agent-core `c08d6f8a5` 和
agent-protocol `3d70ab8a` 的 `e2a-python-sdk`。基线 `25f42ec81` 带新增用例运行
`test_cron_scheduler.py -k "TestDropRunEvents or TestReloadKeepsDueUnconsumedEvents"`，12 项通过。
候选用 `python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests/gateway/` 的
`test_cron_scheduler.py`、`test_cron_claimed_run_retention.py`、`test_cron_db_claims.py`、
`test_cron_etcd_store.py`、`test_message_handler_cron_push.py`（279 项）与
`tests/integration/gateway/test_agentos_cron_placement.py`（1 项），全部通过。
覆盖首次唤醒保留、补发、移除后重排、主循环消费时重排、重载清理和本地双节点归属。未运行全仓或真实集群。

同进程固定时钟，从空堆按序给 3,000 个运行各排一次 wake 和 push，每十个运行额外排重复 wake 和
一次 push_update。逐项比对 6,300 个堆项的时间、序号、类型、运行和任务标识一致后，交替测量 5 轮。
`_schedule_event` 总耗时中位数从 319.39 ms 降至 15.37 ms。仅测内存入队，不含存储、重载计算或投递；
后续堆写入路径变更需复验索引一致性。
