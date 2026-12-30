---
id: B_20261230_0912_cluster-identity-publication
title: 迟到的集群身份读取覆盖本机已完成的变更
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [config, config_poll]
files:
  - agent_gateway/config/cluster_identity.py
  - agent_gateway/config_poll/syncer.py
  - tests/unit_tests/gateway/test_cluster_identity_service.py
designs: [D-20261230-0907-cluster-identity-publication]
---

# 迟到的集群身份读取覆盖本机已完成的变更

## 现象与根因

点查或轮询已取到旧行，`ClusterIdentityService.delete` 在它返回前清空身份，旧结果仍能写回。
基线准入测试中，`ManagerDbGrantSource.active_grants` 继续尝试连接 Manager 库，未在缺少实例时停止。
迟到的空行也能清除新身份，失败回调能错误地延长新身份缓存。首次空轮询还会因默认空快照漏掉冷加载后的删除。

数据库行版本不能标识本机等待期间的发布，尤其是删除。按 `D-20261230-0907-cluster-identity-publication`
在异步读两侧比较对象身份，过期点查返回当前对象，过期轮询不提交快照。
不能把所有表的首次空结果都视作删除，否则会改变日志脱敏使用内置规则的条件。

## 证据与限制

2026-12-30，`4bef5b0c3` 与[候选](../../features/F_20261230_0912_cluster-identity-publication.md)的
五个差异用例覆盖准入未连接、空行与失败、轮询重试及空表恢复。控制时钟前进 60 秒，验证旧读失败不延长新身份的 30 秒缓存。

另用临时 SQLite、正式 `CLUSTER_IDENTITY_TABLE_DEF`、`DbPersistentBackend`、`EnterpriseRecordRepository`
及 `ClusterIdentityService`。对 `get` 和 `list` 各在真实读取完成后用事件挂起返回，期间分别删除或更新为 `new`，
再释放点查或轮询。四组中独立 SQL、进程缓存与 `current_instance_id()` 都分别为空或 `new`，再次轮询也一致。
该实验隔离其余轮询表，只说明同一事件循环内的交接，不保证已经取到实例 ID 的授权查询会被中止。
