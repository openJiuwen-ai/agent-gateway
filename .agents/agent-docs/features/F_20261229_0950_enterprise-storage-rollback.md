---
id: F_20261229_0950_enterprise-storage-rollback
title: 企业存储装配按资源归属回滚
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [storage_assembly, storage, enterprise/db, config_poll, config/enterprise, application]
files:
  - agent_gateway/application/services.py
  - agent_gateway/config/enterprise/access.py
  - agent_gateway/config_poll/scheduler.py
  - agent_gateway/enterprise/db/database.py
  - agent_gateway/storage/cleanup.py
  - agent_gateway/storage_assembly/db_connection.py
  - agent_gateway/storage_assembly/lifecycle.py
  - agent_gateway/storage_assembly/setup.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_config_poll_scheduler_wiring.py
  - tests/unit_tests/gateway/test_config_repository_order3.py
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
  - tests/unit_tests/gateway/test_storage_assembly_rollback.py
  - tests/unit_tests/storage/test_db_connection_lifecycle.py
  - tests/integration/gateway/test_storage_assembly_sqlite.py
  - docs/zh/explanation/architecture.md
  - docs/en/explanation/architecture.md
designs: [D-20261229-0928-enterprise-storage-rollback]
---

# 企业存储装配按资源归属回滚

## 决策与边界

2026-12-29，依据[设计](../designs/active/D-20261229-0928-enterprise-storage-rollback/design.md)
新增[装配与释放规约](../specs/storage/S_02_assembly-lifecycle.md)。这是启动交接的独立决定；
不替代[同步桥接任务所有权](F_20261225_1311_storage-scheduled-awaitable-ownership.md)或 AG-UI 选库规则。
[故障记录](../bugfix/storage_assembly/B_20261229_0950_enterprise-storage-rollback.md)保留基线复现过程。

- D-01：`setup._assemble` 统一开关、创建、注入和交接。`Binding` 把同一槽位的读、写和构造放在一起。
  企业表按名称注入，逆序清理只处理身份吻合的对象。补接线失败只撤销增量，保留原上下文。
  全局入口没有租户范围，故拒绝重叠发布，而非覆盖并在失败时恢复快照。
- D-02：`Database` 在同一就绪锁下管理临时句柄、活动令牌和关闭。适配器保留校验职责；
  直接读者在交接后才可复用新句柄。轮询器在原启停锁中记录身份，运行中的外部任务不归装配层。
  不把连接引用反查和版本判断放进通用 backend。
- D-03：应用只登记非空上下文。失败和退出复用一份清理任务，等待方重复取消不打断实际清理。
  实现中把装配状态单列到 `storage_assembly/lifecycle.py`，通用等待逻辑放到 `storage/cleanup.py`，
  便于数据库和适配器共用，不引入向装配层的反向依赖。与设计的职责和交接点一致。

## 执行与证据

2026-12-29，Windows、Python 3.14.0，Runtime Foundation `a359e1eacacd7de75f229040c43ddc59d006e266`。
基线 `7c541de9b` 与本记录所在候选使用相同虚拟环境，入口为 `python -m pytest --no-cov -q -o log_cli=false`。

| 验证 | 范围及观察 | 结果 |
| --- | --- | --- |
| V-01、V-04 | `tests/integration/gateway/test_storage_assembly_sqlite.py` 独立进程，同一循环同一临时库。首表成功后报错，严格警告下再开失败也释放；记录普通重开警告后写会话，第二次启动后迟到释放旧上下文，再查会话。用 sqlite3 核对首表、预置行及会话 | 通过 |
| V-01 至 V-07、V-09 | `test_storage_assembly_rollback.py` 和 `test_db_connection_lifecycle.py`。真实装配与调度器，可控 handler、事件和单点故障。核对 getter、原错、令牌、任务终态、断连次数以及清理受阻时拒绝接管 | 30 + 7 项通过 |
| V-05、V-06、V-08 | `test_enterprise_link_mtls.py` 的 `test_enforced_startup_requires_database_binding_without_profile_marker` 和 `test_enterprise_mtls_off_accepts_database_without_binding`，以及 `test_application_assembly_contract.py`。实际 SQLite 绑定修正后重试，非企业子进程无 Runtime Foundation，应用侧未交接不清理 | 通过 |
| 组合回归 | `tests/unit_tests/storage`，接着按文件名顺序执行 gateway 下 `test_` 前缀后匹配 `ag_ui`、`application_assembly_contract`、`cluster_identity`、`config_poll`、`config_repository_order3`、`cron_db`、`session_map_repository_wiring`、`storage_assembly_rollback`、`storage_config_write_lock` 的文件，最后运行上述绑定用例 | 基线 557 通过、1 失败；候选 594 通过、1 失败，无新增失败 |
| 独立复测 | `test_cron_db_store.py`、`test_cron_db_claims.py`、`test_storage_async_bridge.py` 及上述 SQLite 集成，独立 pytest 进程 | 25 通过，含与组合重复的用例 |
| 依赖边界 | `scripts/check_no_jiuwenswarm_import.py --include-tests --baseline` 对照既有 6 处基线 | 新增 0 处 |

2026-12-29，变基到 `69a7830fe`，本项实现和测试不变。按上述入口单独重跑回滚、数据库生命周期、
配置轮询接线、配置仓储、应用装配和上述两组企业绑定测试，128 项通过。另起进程重跑 Cron DB、
同步桥接和临时 SQLite 集成，27 项通过。含测试的依赖守卫与该基线同报 6 处。
本次分组复测没有重跑原组合顺序，不能据此认定下述测试顺序问题已消失。

2026-12-30，变基到 `77a34a4bd`，保留新基线的 Redis 生命周期测试和存储交接测试。
按上次分组将企业绑定扩大至整个 `test_enterprise_link_mtls.py`：基线 133 通过、候选 170 通过，
两者均仅共享端口和托管出站两项 mTLS 测试失败（`Missing Authority Key Identifier`），未放宽证书校验。
独立进程重跑 Cron DB、同步桥接和临时 SQLite，27 项通过。应用装配后紧接以下 Cron 选库用例，
78 项通过（有重复），该顺序未再复现旧失败；未重跑最初的完整组合。含测试的依赖守卫已有 5 处、新增 0 处。

## 结论与遗留

已核对应用到存储、企业库、配置仓储与轮询的交接及配对释放，同步中英文架构说明。
组合唯一失败为 `test_cron_db_store.py::test_gateway_factory_picks_store`：先运行应用装配用例后企业版得到 etcd，
单跑通过；干净基线同序复现。本次不改变 Cron 策略或其测试隔离。

Runtime Foundation 动态注册同名 ORM 类时已有 `SAWarning`。复核设计第 9 节后保持原警告策略；
严格模式不能保证同进程重开成功，本次保证失败时释放，不跳过注册或校验。普通策略下已验证真实重试和数据保留。
未提供专用 MariaDB、PostgreSQL 环境，未验证网络连接池、分布式部署或真实 AgentServer。
驱动、表目录、装配入口或调度器变更后须重跑对应生命周期测试及真实数据库验证。
