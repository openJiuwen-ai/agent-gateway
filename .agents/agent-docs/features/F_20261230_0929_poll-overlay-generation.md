---
id: F_20261230_0929_poll-overlay-generation
title: 审计和网页脱敏按本机生效版本核对轮询结果
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [config_poll, channel_manager/web, enterprise/capabilities/audit]
files:
  - agent_gateway/config_poll/appliers.py
  - agent_gateway/config_poll/syncer.py
  - agent_gateway/channel_manager/web/sensitive_mask.py
  - agent_gateway/enterprise/capabilities/audit/audit_gate.py
  - tests/unit_tests/gateway/test_config_poll_overlays.py
designs: [D-20261230-0919-poll-overlay-generation]
---

# 审计和网页脱敏按本机生效版本核对轮询结果

2026-12-30，Refs #121。按[设计](../designs/active/D-20261230-0919-poll-overlay-generation/design.md)
实施，无方案偏差。沿用[既有表顺序](F_20261224_1947_config-poll-table-order.md)和存储查询。

## 决策

本机配置可能由冷加载、管理面或轮询写入。审计闸门每次发布时记录版本，网页脱敏复用配置缓存版本，
并以管理端是否有覆盖区分明确关闭和文件回退。处理器按表读取版本及覆盖标志；同步器只记成功应用的状态，
不复制规则或审计正文。等待查询时如有本机发布，放弃这次读取；下一轮仍按库中行和本机状态核对。
这不增加数据库访问或逐帧工作。变基至 `2616fd3d5` 后，集群身份表继续按主仓的身份对象引用独立核对，
不使用审计与脱敏的覆盖标志。其余表不参与本机版本判断，保留首次空表不应用的行为。

## 验证与边界

Windows、Python 3.14.0、agent-core `386ec418`、security-mask `40cc6de2`。
`python -m pytest --no-cov -q -o log_cli=false` 在 `4bef5b0c3` 上原有 664 项通过，
加[故障记录](../bugfix/config_poll/B_20261230_0929_poll-overlay-generation.md)所述 5 项后候选 669 项通过，范围为 `tests/unit_tests/` 下：

- `gateway/test_{config_poll_*,cluster_identity_*,sensitive_mask_stream,poll_store_reads,web_http_user_plane,config_repository_order3,gateway_lazy_exports,application_assembly_contract,app_web_handlers}.py`；
- `channel/test_sensitive_mask.py`、`enterprise/audit`、`enterprise/test_audit_emit_provider.py`、`storage`。

单独导入 `agent_gateway.config_poll` 未加载审计闸门和网页脱敏模块。
`scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧同为 6 处，新增 0 处。
未跑全仓和真实多副本联调。不对跨线程写入或副本间事务排序；若这两张表在版本复核与本机发布之间
增加异步等待，需重新验证交接。
