---
id: F_20261229_2354_team-store-call-deadline
title: 团队共享库按跨线程等待结果决定取消与重连
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/db]
files: [agent_gateway/enterprise/db/team_store_actor.py, tests/unit_tests/enterprise/test_team_store_call_deadline.py]
designs: [D-20261229-2350-team-store-call-deadline]
---

# 团队共享库按跨线程等待结果决定取消与重连

## 实施与决策

本项新决定只涉及运行中 `TeamStoreActor.call` 的两处等待，不替代首次连接的生命周期决策。
未找到专属 spec；依据 actor 的取消约束、共享路由查询和配额调用核对。沿用方案 A，无目标偏差。

`Future.exception(timeout)` 只负责等终态。操作完成后在等待异常处理区外读取结果，
避免用操作异常决定是否取消。取消宽限期内也不再因操作抛出超时而重连。
相比事后检查 `done()`，这一做法不会将刚发生的等待超时改判为迟到成功。
故障依据见 [B_20261229_2354_team-store-call-deadline](../bugfix/enterprise/db/B_20261229_2354_team-store-call-deadline.md)。

路由绑定查询与配额事务每次正常调用多读取一次已结束的 Future，不增加提交、SQL、线程或额外等待。
保留真实等待超时、拒绝取消时的重连、旧版别名和个人版路径；不据此推断端到端性能。

## 证据与限制

2026-12-29，Windows，`306231b8a` 与本项工作树，Python 3.14.0、pytest 9.1.1、agent-core `386ec418`。

| 操作 | 结果 |
| --- | --- |
| `pytest --no-cov`：`tests/unit_tests/enterprise/` 的 `test_team*.py`、`test_quota*.py`，`tests/unit_tests/gateway/` 的 `test_team_store_policy_sql.py`、`test_team_route_binding.py`、`test_application_assembly_contract.py` | 基线已有 212 项通过，候选 218 项通过 |
| 新增 6 项在同一 pytest 进程重复收集列表 40 次 | 240 次通过；以事件同步操作启动和收尾，不等待生产时限 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` | 与基线同为非零，同一组 5 个 workspace 引用及 1 个既有测试文件解析异常 |

Python 3.11.18 环境缺 pytest，仅独立验证标准库跨线程 Future 对已完成操作异常和等待超时的区分。
未联调真实数据库或企业集群。重连失败后的自动恢复和并发重连协调不在本项范围；
修改 Future 交接、取消时序或重连条件时需重验。
