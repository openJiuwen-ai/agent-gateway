---
id: F_20261230_0912_cluster-identity-publication
title: 集群身份按读库前的缓存对象确认发布资格
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [config, config_poll]
files:
  - agent_gateway/config/cluster_identity.py
  - agent_gateway/config_poll/appliers.py
  - agent_gateway/config_poll/syncer.py
  - tests/unit_tests/gateway/test_cluster_identity_service.py
  - tests/unit_tests/gateway/test_config_poll_recovery.py
designs: [D-20261230-0907-cluster-identity-publication]
---

# 集群身份按读库前的缓存对象确认发布资格

2026-12-30，Refs #121。按[设计方案](../designs/active/D-20261230-0907-cluster-identity-publication/design.md)
落地，无设计偏差。这是[配置域仓储读取](F_20261224_1638_cluster-identity-repository.md)之外的并发决策，
不改变[用户面准入](../specs/enterprise/S_01_user_plane_auth.md)的实例来源、授权视图查询或错误码。

## 决策

配置域用 `remember_cluster_identity_row` 统一点查与轮询的空行、字段和 data 处理。
只有仍持有读前身份的读取才能发布。`ConfigPollSyncer` 保留上次成功应用的对象引用，
本机身份被替换后，即使数据库行快照不变也重新对齐；首次读到空表同样生效。
其他表的首次空结果仍不触发应用。读失败节流只针对原对象，不给后继身份延长缓存。

不让读写共用一把跨 I/O 的锁，管理面无需等待慢读。命中缓存路径不变；未命中和轮询仅增加常量次引用判断，
不增加查询或任务。并发读可能丢弃较晚完成的新行，下一次轮询或缓存过期可重读；这不是跨进程版本排序。

## 验证

Windows、Python 3.14.0、agent-core `386ec418`，基线 `4bef5b0c3`。在生产代码未改时加入
`test_cluster_identity_service.py` 的五个用例，9 通过、5 失败；候选 14 通过。
`python -m pytest --no-cov -q -o log_cli=false` 共 590 通过，覆盖 `tests/unit_tests/` 下：

- `gateway/test_{cluster_identity_*,config_poll_*,poll_store_reads,user_preference,enterprise_user_plane_entries,web_http_user_plane,ag_ui_user_plane,config_repository_order3,application_assembly_contract,gateway_lazy_exports}.py`；
- `channel/test_web_handshake_user_plane.py`、`enterprise/user_plane_auth`、`config`、`storage`。

临时 SQLite 的四组读写交错见[故障记录](../bugfix/config/B_20261230_0912_cluster-identity-publication.md)。
`scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧同为 6 处，新增 0 处。未跑全仓、
外部 Manager 或企业多副本联调。若改为原地更新、跨线程发布或在身份处理器发布前增加异步等待，需重验。
