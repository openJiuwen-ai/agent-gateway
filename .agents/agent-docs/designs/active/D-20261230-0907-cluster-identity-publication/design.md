---
id: D-20261230-0907-cluster-identity-publication
title: 集群身份异步读取与缓存发布设计方案
slug: cluster-identity-publication
stage: active
status: in-development
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: enterprise
modules: [config, config_poll]
scope: 单事件循环内集群身份点查、轮询与本地写入的交接
related: [D-20261205-1646-enterprise-user-plane-auth]
type: D
files: []
---

# 集群身份异步读取与缓存发布设计方案

## 背景与目标

用户面准入通过 `current_instance_id()` 取本机所属实例，进而筛选 Manager 授权视图。
缓存过期后的点查和企业配置轮询都可能先读到旧行，在管理面删除或替换身份后才返回。
两者目前都能重新发布旧行。仅靠轮询的 `id:revision` 也不能判断上次应用的结果是否仍在本机生效。

目标是让跨过本机新发布的读结果失效，包括旧空行与读失败；后续轮询可以纠正本机与库的差异。
本项补充 [配置域仓储读取决策](../../../features/F_20261224_1638_cluster-identity-repository.md)，
保留其仓储来源与 30 秒缓存，不修改 [用户面准入规约](../../../specs/enterprise/S_01_user_plane_auth.md)
第 2、4 节的授权查询、失效和依赖不可用规则。

## 方案与取舍

选 A：以 `remember_cluster_identity` 每次新建的 `ClusterIdentity` 对象标识一次发布。
同值写入、再次清空也会更换对象，所以比较引用而非字段。读库前后分别检查，过期的结果不参与发布。
同步器还保留上次应用的对象引用，和表快照一起判断能否跳过。额外保留至多一个身份，不增加数据库访问。

```mermaid
sequenceDiagram
    participant R as 点查或轮询
    participant C as 进程身份缓存
    participant DB as Gateway 库
    participant M as 管理面
    R->>C: 取得对象 A
    R->>DB: 异步读
    M->>DB: 删除成功
    M->>C: 发布已加载的空身份 B
    DB-->>R: 返回已取出的旧行
    R->>C: 检查 A 是否仍是当前对象
    C-->>R: 否，当前为 B
    Note over R: 点查返回 B，轮询不推进快照
```

备选 B 是让所有读写共用异步锁，须改管理面写入、删除和轮询，且慢查询会阻塞新身份发布。
仅比较 revision 也不够，空表没有版本且重建可从 1 开始。若将来支持多线程直接发布或行携带全局递增版本，再评估同步机制。

## 详细设计

1. `config.cluster_identity` 复用同步 `peek_cluster_identity() -> ClusterIdentity`。
   新增内部协作函数 `remember_cluster_identity_row(row: dict | None) -> ClusterIdentity`，统一点查与
   `config_poll.appliers.apply_cluster_identity_table(ctx: TableApplyContext) -> None`（异步）的行转换。
   仍由轮询处理器选首行并告警；空行发布已加载的空身份，非字典 data 不进入缓存。管理面成功写后仍直接发布。
2. `async reload_cluster_identity_from_db() -> ClusterIdentity` 在 `repo.get()` 前捕获当前对象。
   若返回时已经更换，直接返回当前对象，失败也不能为新对象续期。未更换时成功发布；失败沿用原节流和告警。
   `current_cluster_identity` 命中缓存时仍然不访问存储。实例为空时 `ManagerDbGrantSource.active_grants`
   仍须在连接 Manager 库之前报 `GrantsUnavailable`。
3. `ConfigPollSyncer` 为 `cluster_identity` 记录上次成功应用的对象，初值 `None`。
   `async _sync_table(self, table: str, apply_fn) -> None` 在 `list_table_records` 前捕获本机对象；
   若读取期间发生发布，放弃本轮该表，不做应用或快照提交。否则仅在本机对象与上次应用一致且行快照也相同时跳过。
   首次成功读取空表也要清除可能残留的冷加载身份。应用成功后才记录两项；读或应用失败下轮再试。
   其他五张表仍按原有快照判定，尤其不能把首次空的日志脱敏规则表当成主动清空。

### 一致性边界与限制

检查到发布之间不能让出事件循环。现有身份处理器虽为异步接口，但内部同步完成选择与发布。
取消沿原链路传播，不创建后台重试。并发读以最先成功发布者为准；丢弃的读不保证一定更旧，
本机之外的写入仍靠后续轮询或缓存过期发现。此方案不排序跨进程事务、并发管理面写入或已经取得 ID 的在途授权查询。
没有待决接口、配置、持久化格式或迁移步骤；回退本项代码即可恢复旧行为。

## 实施与验收

先在 `test_cluster_identity_service.py` 以存储替身控制读返回顺序，再调整缓存与轮询，最后重验准入和装配。
沿用现有准入规约，无新用户接口。实际结果由独立实施及故障记录维护。

| 场景 | 通过条件 |
| --- | --- |
| 点查等待期间管理面清空身份 | 旧行不能恢复原 ID；准入按不可用处理，不发起授权查询 |
| 点查期间发布新身份，随后读到空行或读失败 | 当前请求返回新身份，缓存对象和新身份时间戳不变 |
| 轮询读期间删除或替换身份 | 旧结果不生效，下一轮仍能应用该行版本，未变化不重复发布 |
| 冷加载后删行或两轮间本机发生发布 | 即使前后库快照同为空也能重新对齐；读失败不清空 |
| 无交错及其他配置表 | 保留缓存命中、空值、节流、失败恢复、处理顺序和其他表跳过规则 |

## 确认与交接

2026-12-30：按用户对持续重构后续方案的预授权采用方案 A，交由 `jw-dev` 实现。
这不是独立人工评审或合入确认。
