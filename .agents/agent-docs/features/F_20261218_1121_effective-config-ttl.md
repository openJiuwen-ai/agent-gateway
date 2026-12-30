---
id: F_20261218_1121_effective-config-ttl
title: 企业生效配置缓存按写入时间回收过期项
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/enterprise/config/effective
files:
  - agent_gateway/enterprise/config/effective/loader.py
  - tests/unit_tests/enterprise/test_effective_config_cache.py
  - tests/unit_tests/enterprise/test_effective_config_lock_release.py
designs: []
design_note: 单模块内部重构，沿用已有 TTL、并发查询与失效语义。
---

# 企业生效配置缓存按写入时间回收过期项

2026-12-18，Refs #121。此前实例资源行、Agent 模板行与模板实体每 32 次访问
遍历一次全部缓存，即使所有条目都有效。该模块没有单独的缓存 spec，本记录说明实现取舍。

## 决策

每个缓存实例的 TTL 固定，查询完成时用单调时钟记录写入时间，同一批次共用时间戳。
用 `OrderedDict` 将覆盖写入移至末尾，读取不改变顺序，定期回收只需删除连续的过期项。
遇到第一条仍有效的记录即可停止；恰好达到 TTL 时仍有效。代价是每项额外的顺序维护开销。
不使用按访问排序的 LRU，避免热点读取改变过期顺序；不增加后台任务或额外的到期时间索引。

两种缓存共用过期、锁管理和失效代次检查，实例资源行和 Agent 模板行仍按键合并查询，
模板实体仍按表加锁并在锁内复查缺失 ID。管理面刷新缓存后，先前开始的查询可以返回给原调用者，
但不能覆盖新代次。公开入口、查询条件和返回顺序沿用原契约。

## 验证

- Windows / Python 3.14，基线 `f076fb2aa` 与本次差异。在 `_TtlSingleFlightCache`
  通过 `get_or_fetch` 预填不同键，全部有效时用 `timeit.repeat` 测 `_purge_expired`
  （5 组，每组 200 次，取每次耗时的中位数）。1,000 条约 21.71 → 0.15 微秒；
  10,000 条约 213.62 → 0.13 微秒。仅反映无过期项的清理成本；全部过期仍需线性回收。
- 使用项目锁定的 agent-core `c08d6f8a`、E2A `3d70ab8a`。旧环境缺少扩展依赖；
  对齐依赖并预加载 `pysbd` 避免其首次编译警告后，`pytest --no-cov` 执行
  `tests/unit_tests/enterprise/test_effective_config_cache.py`、`tests/unit_tests/gateway/test_cron_model_validation.py`
  和 `tests/unit_tests/gateway/test_app_web_handlers.py`，320 项通过。
- 通过实际配置加载入口和模拟数据库验证 TTL 边界、批量读取顺序、并发查询和刷新期间的旧值回填。
  未连接真实企业数据库。若引入可变 TTL 或命中续期，需重新验证按写入顺序清理的前提。

## 2026-12-30：零 TTL 边界回归

基于 `2616fd3d5`，Refs #121。按键锁测试沿用本模块的局部可控时钟做法，明确区分
写入当刻与过期之后。保留真实加载、锁释放和清理，不调整生产 TTL 或事件循环时钟。
Windows Python 3.11.18 运行 `python -m pytest --no-cov tests/unit_tests/enterprise`，
873 项通过；Python 3.14.0 运行上述两个缓存测试文件，10 项通过。依赖守卫对照基线新增 0 处。
未跑全仓或连接真实企业数据库。复现与断言见[按键锁故障记录](../bugfix/enterprise/B_20261219_1710_effective-config-lock-release.md)。
