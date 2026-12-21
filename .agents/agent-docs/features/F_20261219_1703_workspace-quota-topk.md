---
id: F_20261219_1703_workspace-quota-topk
title: 工作区用量按页保留排名后再匹配配额策略
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/enterprise/config/manager_config/core/quota
files:
  - agent_gateway/enterprise/config/manager_config/core/quota/workspace_quota_usage.py
  - tests/unit_tests/enterprise/test_workspace_quota_usage.py
designs: []
design_note: 仅调整查询内部计算顺序，接口与用量存储契约不变。
---

# 工作区用量按页保留排名后再匹配配额策略

2026-12-19，Refs #121。首次记录 Manager 用量查询的排序决策。

## 决策

`compute_quota_status` 不改变已经归一化的非负用量。查询按用量降序、用户、群组和机器人升序排列，
因此落在前 K 名之外的记录不会在读下一页时重新入选。每页合并前页的候选并稳定排序，
保留最多 K 条，最后只为返回项计算配额和格式化时间。完全同分时仍以读取顺序为准。

不在仓储层只取第一页：过滤无效身份以及归一化后的多字段排序不能用单列排序代替。
仍须读取所有匹配页；若策略开始影响排名或可见性，需重验提前截断的前提。

## 验证

Windows / Python 3.14，基于 `c7a957059`，`python -m pytest --no-cov -q tests/unit_tests/enterprise`：621 项通过。
通过 `list_workspace_quota_usage` 调用服务，模拟分页仓储，1,001 条取前 2 条时策略匹配从 1,001 次降至 2 次，
仍读取三页；覆盖跨页同分、空群组过滤、异常用量、默认策略及时间格式。未连接真实数据库或 Manager。
