---
id: F_20261229_2344_team-store-startup-rollback
title: 团队共享库启动成功后再发布连接和工作线程
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/db]
files:
  - agent_gateway/enterprise/db/team_store_actor.py
  - tests/unit_tests/enterprise/test_team_store_startup.py
  - tests/unit_tests/enterprise/test_team_store_reconnect.py
designs: [D-20261229-2336-team-store-startup-rollback]
---

# 团队共享库启动成功后再发布连接和工作线程

## 范围与决策

这是针对 `TeamStoreActor` 首次启动的新决定，沿用设计方案 A，无目标偏差。
未找到该线程的单独 spec；以模块的专属循环约束、工厂和旧导出为依据。
路由绑定、配额和遗留占用回收仍通过工厂取得已连接的实例，不改变 SQL 或个人版路径。

- `start()` 持有本轮线程和循环。线程未启动时直接关循环；启动后由工作线程的
  `asyncio.Runner` 收尾。初始化不再改写 actor 的连接或超时，调用方取得结果后才发布。
- `_start_on_loop()` 在同一循环上取消并等待本轮任务，处理迟到的成功结果。
  不取消跨线程 Future，以免丢失迟到结果；也不在等待方同步 join 可能阻塞的数据库线程。
- `_init()` 失败时保留并等待断开任务，避免启动超时截断清理。重连消费同一返回值，
  复用断开和释放引擎的兜底，不改变查询超时后的重连条件。故障过程见
  [B_20261229_2344_team-store-startup-rollback](../bugfix/enterprise/db/B_20261229_2344_team-store-startup-rollback.md)。

## 验证与限制

2026-12-29，Windows、Python 3.14.0、pytest 9.1.1、agent-core `386ec418`。
对照 `306231b8a` 与基于它的本项工作树：

| 范围 | 结果 |
| --- | --- |
| `pytest --no-cov`：`tests/unit_tests/enterprise/test_team*.py`、`test_quota*.py` 和 `tests/unit_tests/gateway/` 下的 `test_team_store_policy_sql.py`、`test_team_route_binding.py`、`test_application_assembly_contract.py` | 基线 212 通过，候选 220 通过，包含旧导出与装配约束 |
| 新增启动用例在同一 pytest 进程中将收集列表重复 40 次 | 320 次通过，结束后没有名为 `team-store` 的线程；成功实例由夹具在各例结束时停止 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` | 两侧均为非零，同一组 5 处 workspace 引用和 1 个已有测试文件解析异常 |

2026-12-30，变基到 `d6bfc0600`，保留同代连接共用一次重连的行为。新合入的重连测试替身缺少
`create_task`，导致失败分支虽然通过，却未断开候选连接，日志记录的也是替身错误。
补齐替身并核对候选恰好断开一次、日志保留原连接错误。同范围复测 243 项通过，含测试的反向依赖守卫无新增。

2026-12-30，基于 `2616fd3d5`。重连测试用独立的模块日志器直接接入 `caplog.handler`，
在应用脱敏前核对原始异常，不修改生产日志或进程级配置。向原模块日志器挂载
`SensitiveDataFilter` 时，重连文件从 3 项通过、1 项失败恢复到 4 项通过。
同范围扩大回归 249 项通过，含测试的反向依赖守卫无新增。

同日复验发现独立日志器不能隔离进程级的源头脱敏。现改由两个重连任务验证异常身份，
日志只验证实际输出，详见上述故障记录。开启 `install_source_record_masking()` 后，
在 Windows 的 Python 3.14.0 和 3.11.18 上分别将重连文件 4 项重复 20 轮，各 80 次通过。
3.11 为本地对照环境，使用同版本 SQLAlchemy 2.1.5 的 Python 实现。3.14 下另跑上述
团队、配额、路由及装配等 249 项全部通过，含测试的反向依赖守卫无新增。

使用真实线程和事件循环、替身数据库。没有联调外部 MySQL、PostgreSQL 或企业集群。
驱动调用永久不返回时不能强制回收线程；成功实例仍按进程寿命使用。驱动、取消逻辑或
连接发布时机变化时需重验超时重试、断开顺序和旧连接隔离。
