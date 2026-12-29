---
id: F_20261219_1738_cron-etcd-migration-delta
title: 定时任务只回写需要迁移且版本未变的 etcd 记录
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/runtime/cron
files:
  - agent_gateway/runtime/cron/cron_job_mutations.py
  - agent_gateway/runtime/cron/etcd_store.py
  - tests/unit_tests/gateway/test_cron_etcd_store.py
designs: []
design_note: 沿用现有模式推断和版本条件写接口，不改变任务格式或公开契约。
---

# 定时任务只回写需要迁移且版本未变的 etcd 记录

2026-12-19，Refs #121。首次记录工作模式增量迁移的写回规则，不改变监听重载的重试策略。

## 决策

文件后端一次保存整个文档，etcd 则按任务分键存储。原先两个后端都只看整批是否发生迁移，
导致 etcd 只要读到一条旧记录就会无条件写回所有任务。现在两个后端共享逐条判定，文件后端仍汇总变更标记。

etcd 完成整批 JSON 解码后，才对有变更且键与 ID 一致的记录按原 `mod_revision` 条件写入。
版本缺失或为零时不写，因为零表示仅在键不存在时创建。遇到版本冲突不重试旧值，避免覆盖并发编辑或恢复已删除的任务。
当前读取仍返回本次快照推断的模式；下一次读取依据新版本重新判断。单条回写失败不阻断其他任务。

## 验证

Windows / Python 3.14，基线 `2b2c7483c`。模拟 etcd 在 100 条已有模式的任务和 1 条旧任务上，首次写入由 101 次降为 1 次，
再次读取无写入。基线还复现了并发编辑被覆盖和删除后重建，本分支均保留并发结果。覆盖无效版本、键不匹配、单条写失败和严格解码失败。

`python -m pytest --no-cov -q` 运行 `tests/unit_tests/common/test_etcd_client.py` 和 `tests/unit_tests/gateway/` 下的
`test_cron_{etcd_store,job_mode,scheduler,factory,store_fail_closed,file_migration,migration_recovery}.py`：
基线 318 项、本分支 324 项通过。两者均有 `cron-live-redis-publisher` 跨事件循环异常日志，未改动该队列。
未连接真实 etcd 集群。
