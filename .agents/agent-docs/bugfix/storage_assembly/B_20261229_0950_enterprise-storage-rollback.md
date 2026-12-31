---
id: B_20261229_0950_enterprise-storage-rollback
title: 企业启动未交接存储时残留连接与仓储
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [storage_assembly, enterprise/db, config_poll, application, storage]
files:
  - agent_gateway/storage_assembly/setup.py
  - agent_gateway/storage_assembly/lifecycle.py
  - agent_gateway/storage_assembly/db_connection.py
  - agent_gateway/storage/cleanup.py
  - agent_gateway/enterprise/db/database.py
  - agent_gateway/config_poll/scheduler.py
  - agent_gateway/application/services.py
  - tests/unit_tests/gateway/test_storage_assembly_rollback.py
  - tests/integration/gateway/test_storage_assembly_sqlite.py
designs: [D-20261229-0928-enterprise-storage-rollback]
---

# 企业启动未交接存储时残留连接与仓储

## 现象与影响

2026-12-29 在 `7c541de9b` 使用企业版、单副本、临时 SQLite、内存瞬态后端与关闭的轮询，从
`start_gateway_storage` 分别注入故障。表初始化失败后 `Database` 仍缓存 handler；
memory 工厂失败时已可读到 SessionMap 和三项配置仓储；审计冷加载等待中取消后仍可读到
35 个企业表入口和全局 store。此时服务层还没有收到上下文，无法登记回滚。
直接重复装配还允许旧上下文清除新一轮入口。`teardown(None)` 在报错前已停止无关轮询并清空 store。

## 根因与决策

连接缓存、仓储注入、轮询启动和调用方接手发生在不同时间。用最后一步的返回值推断前几步的资源归属会漏清理；
无条件执行原 teardown 又会误关外部资源。按[设计 D-01 至 D-03](../../designs/active/D-20261229-0928-enterprise-storage-rollback/design.md)
分别在数据库、调度器和装配层记录实际持有者。清理前逐项检查身份，不能用旧快照覆盖后来的对象。
应用侧仅记录已交接的结果。

## 回归与防错

Windows、Python 3.14.0，候选基于同一 SHA。`test_storage_assembly_rollback.py` 从启动、兼容入口和
手工接线进入，控制初始化、工厂、setter、各项冷加载、轮询和退出时序，检查全部进程入口、任务和断连次数。
开发中另复现轮询降级回收期间取消被吞，独立等待回收任务后 `test_cancellation_during_optional_poll_recovery_still_aborts_startup`
可观察到原取消且没有残留。`test_storage_assembly_sqlite.py` 用独立 sqlite3 连接核对已提交的表、预置行和会话。

新增资源应遵循[装配与释放规约](../../specs/storage/S_02_assembly-lifecycle.md)的成对登记与身份检查，
同时测试写后抛错及再次取消。上游映射重复声明、网络库及重验条件见[实施记录](../../features/F_20261229_0950_enterprise-storage-rollback.md)。
