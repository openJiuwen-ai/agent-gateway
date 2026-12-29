---
id: B_20261219_1710_effective-config-lock-release
title: 企业生效配置缓存的按键锁随最后一个使用者释放
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/enterprise/config/effective
files:
  - agent_gateway/enterprise/config/effective/loader.py
  - tests/unit_tests/enterprise/test_effective_config_cache.py
  - tests/unit_tests/enterprise/test_effective_config_lock_release.py
designs: []
design_note: "沿用 #242 已确认的按键锁引用计数方案，在最新 develop 的缓存基类上合并为单一实现。"
---

# 企业生效配置缓存的按键锁释放

2026-12-19，Refs #121、#242。在 `c7a957059` 上，`_TtlCache` 按键惰性创建
`asyncio.Lock` 用于单飞去重。缓存条目有 TTL 和显式失效，锁对象只有整体
`invalidate()` 才清空，每个曾经加载过的资源/模板都留一把锁，内存随累计
加载过的键数增长，而不是随当前存量增长。

## 决策

按键锁改为引用计数的异步上下文管理器，放在 `_TtlCache` 基类，两个子类共用：
登记先于等待，最后一个持有/等待者退出时摘除登记。`invalidate()` 只推进
generation 并清条目，不再摘锁，避免已登记但尚未 acquire 的调用方被后来者
绕过单飞。`invalidate_key()` 与 `_purge_expired()` 本就不清锁表，行为不变。

原 !449 中两个子类各有一份实现，且 `dict.get` 的默认参数在每次调用时都会
分配一把随后丢弃的锁；本 PR 在基类合并为一份，仅在条目不存在时构造锁。
不使用条数上限或 LRU，锁的生命周期终点就是最后一个使用者。

## 回归

Windows、Python 3.14.0、agent-core `c08d6f8a`。新增的 4 个用例在基线
`c7a957059` 全部失败（锁表残留、失效后绕过在飞单飞），改动后通过。
`test_invalidation_during_fetch_cannot_overwrite_new_generation` 按新语义
调整：失效后后来者排在同一把锁上，在飞读取结束后才取到新值，旧值仍不能
回填新 generation。

改动后执行 `python -m pytest --no-cov`：`tests/unit_tests/enterprise` 共
622 项通过，`tests/unit_tests/gateway/test_cron_model_validation.py` 共
21 项通过。未连接真实数据库。
