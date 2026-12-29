---
id: F_20261224_1947_config-poll-table-order
title: 企业配置按处理器注册顺序轮询
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/config_poll]
files:
  - agent_gateway/config_poll/db.py
  - agent_gateway/config_poll/scheduler.py
  - agent_gateway/config_poll/syncer.py
  - tests/unit_tests/gateway/test_config_poll_recovery.py
designs: []
design_note: 轮询模块内部复用现有处理器顺序，保留版本表约束、读取顺序和快照语义。
---

# 企业配置按处理器注册顺序轮询

2026-12-24，Refs #121。首次记录配置轮询顺序的归属，不改变配置生效条件或存储契约。

## 决策

原来新增轮询表时，除了注册处理器和声明存储版本支持，还要在读库模块再登记一次表名。
`ConfigPollSyncer` 现在从 `TABLE_APPLIERS` 的注册顺序生成固定元组，启动日志和实际轮询共用该顺序。
`db.list_table_records` 直接用存储层的 `POLL_REVISION_TABLES` 限定读取范围，不依赖处理器。

不遍历存储层的无序集合，也不把处理器注册当成数据库支持版本检测的证明。同步器导入时仍校验两侧表集合相等。
用户偏好仍在各表处理后按本机缓存点查，不加入全表轮询。读取失败或应用失败时更新快照的规则不变。

## 验证

Windows、仓库 `.venv` Python 3.14，`PYTHONPATH` 优先使用基线 `804359f5c` 钉住的三份上游源码。
基线带新增用例运行 `test_config_poll_recovery.py`，6 项通过。候选运行 `python -X utf8 -m pytest --no-cov -q -o log_cli=false`
覆盖 `tests/unit_tests/gateway/` 下 `test_config_poll_*.py`、`test_cluster_identity_*.py` 和 `test_user_preference.py`，61 项通过。
覆盖六表访问次序、用户偏好全表拒绝、失败重试、启停接线和 SQLite 版本更新。独立进程在导入前从版本集合排除
`logging_config`，确认触发 `RuntimeError`。反向导入守卫对照基线 6 处，新增 0 处。
未跑全仓或真实企业多副本联调；调整处理器注册或版本表范围时需重验实际读取和生效顺序。
