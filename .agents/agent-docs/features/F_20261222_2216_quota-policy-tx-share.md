---
id: F_20261222_2216_quota-policy-tx-share
title: 团队配额与 swarmflow 策略语句共用执行骨架
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise]
files:
  - agent_gateway/enterprise/config/manager_config/core/quota/policy_tx.py
  - agent_gateway/enterprise/config/manager_config/core/quota/team_quota.py
  - agent_gateway/enterprise/config/manager_config/core/quota/team_swarmflow.py
  - tests/unit_tests/enterprise/test_quota_policy_tx.py
designs: []
design_note: 同包内两个服务的同构事务骨架去重，方法签名、SQL 与异常语义不变，按 jw-coding-flow 评估无需独立设计。
---

# 团队配额与 swarmflow 策略语句共用执行骨架

2026-12-22，Refs #121。`core/quota` 下 `TeamQuotaPolicyService` 与 `TeamSwarmflowPolicyService` 的
`upsert` / `delete` 各自内联同一段骨架：定义 `_op` 协程、在其中用 `run_tx` 开事务、在 `_tx` 里
`conn.execute(statement, params)`，再 `actor.call(_op)` 回到连接线程执行。共 4 处，两族的 `delete`
逐行同构（重复扫描相似度 1.000），差别只有模块内的 `_DELETE_POLICY_SQL` 与 `_require_mysql` 报错文案。

现在骨架只保留一份：`policy_tx.run_policy_statement(actor, statement, params)`；4 个调用点各变成一行，
两个服务不再导入 `run_tx`。生产代码 +38/−34（新增 `policy_tx.py` 32 行，两服务 +6/−34），测试 +172（11 个新用例）。

## 保留的差异（显式留在各服务内，未统一）

| 差异 | team_quota | team_swarmflow |
| --- | --- | --- |
| upsert 语句 | `text(upsert_policy_sql())` | `text(upsert_swarmflow_policy_sql())` |
| delete 语句 | `_DELETE_POLICY_SQL`（`team_quota_policy`） | `_DELETE_POLICY_SQL`（`team_swarmflow_policy`） |
| 绑定参数 | `row` / `{"pid": pid}` | `row` / `{"pid": pid}` |
| `_require_mysql` 报错 | `team quota management requires the enterprise database` | `team swarmflow management requires the enterprise database` |
| `DataError` 处理 | 转成可读 `ValueError`（issue #200） | 不转换，原样上抛 |
| 审计日志 | 无 | `[TeamSwarmflow] policy upserted` |

## 决策

- **共享层只收"执行一条语句"**：语句构造、绑定参数、事务外异常处理与日志都留在服务内，
  共享函数不吞异常、不返回业务结果，避免把两族语义差异塞进同一个函数。
- **语句在调用方线程构造**：基线在 `_tx` 内构造 `text(upsert_policy_sql())`。该构造只依赖
  `team_store_db_type()`，而同一请求里 `_require_mysql()`（经 `use_shared_team_store()`）与
  `policy_enabled_value()` 已经先读过它，因此提前构造不改变可观察行为；差分矩阵覆盖 mysql / postgres 两种方言。
- **`_require_mysql` / `_clean` / `_utc_text` 保持各模块一份**：`test_team_quota_usage_filter` 直接
  monkeypatch `team_quota._require_mysql`，两族报错文案也不同；这三处各只有 2–4 行，合并属于零碎优化。

## 拒绝的方案

- **把 `_require_mysql` / `_clean` / `_utc_text` 搬进共享模块**：会破坏既有测试桩，并把两族各自的报错文案
  退化成参数，收益不足。
- **让共享函数统一处理 `DataError`**：team_quota 必须把 MySQL 1264 转成可读 4xx，swarmflow 基线不转换；
  强行统一会改变其中一族的失败语义。
- **把 `workspace_quota_policy.delete` 一起并入**：它走 `require_enterprise_repository` 仓储而不是团队库 actor，
  机制不同，不是同一段骨架。
- **用表驱动把 4 个调用点收敛成一处循环**：调用点只有 4 个且各自构造语句与参数，表驱动只会把差异藏进数据。

## 验证

- **差分对照**：基线 `bf6309cd7` 的 `team_quota` / `team_swarmflow` 从 git blob 载入，与候选同进程跑同一矩阵
  （2 个服务 × upsert 10 种入参 / delete 7 种 `policy_id` × 2 种数据库方言 × 3 种连接异常 ×
  3 种 actor 状态 × 2 种共享库开关 = 1224 组；覆盖非 dict 入参、缺 `policy_id`、优先级越界、
  `match_expr` 三种形态、`swarmflow` 载荷、`DataError` / `RuntimeError`、actor 未启动 / 超时、
  非企业库），比较返回值、抛出异常、执行语句与绑定参数、actor 调用次数、事务开启次数、
  语句是否落在连接线程以及日志记录，0 处不一致。
- **相关单测**：`test_quota_policy_tx`（新增 11 项）、`test_team_quota_usage_filter`、
  `test_team_quota_policy_match_expr`、`test_team_abandoned_hold`、`test_quota_priority_bounds`、
  `test_workspace_quota_usage`、`test_team_store_policy_sql` 共 52 项通过。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9912 通过 / 46 失败 / 7 错误（junit 53 项）；
  基线与第 5 轮同为 `bf6309cd7`，复用该轮基线运行：9901 通过 / 46 失败 / 7 错误（53 项）。
  候选独有 1 项（`extensions_v2/test_gateway_file_transfer` 的 `[disconnect]` 参数化用例），基线独有 1 项
  （`test_gateway_listener_lifecycle` 监听器停止）；两项在对方工作树单独复跑同样失败，属于既有抖动。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未运行 integration 与 `st_test`；真实共享团队库（MySQL / PostgreSQL）连接未验证，本轮证据基于假 actor 与真实 `run_tx`。

## 遗留

- `team_swarmflow.upsert` 审计日志记录的 `lineno` 因上方删行而变化；logger 名、级别、消息与函数名不变。
- `_clean` / `_utc_text` / `_require_mysql` 仍是两个模块各一份。
- 语句构造时机从连接线程移到调用线程；若未来 `upsert_policy_sql()` 依赖只能在连接线程读取的状态，
  需要改回在事务内构造。
