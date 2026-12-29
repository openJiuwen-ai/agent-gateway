---
id: B_20261228_2109_preference-cache-fill
title: 较早的语言查询在保存完成后把本机缓存改回旧值
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/config/user_preference
files:
  - agent_gateway/config/user_preference/cache.py
  - agent_gateway/config/user_preference/service.py
  - tests/unit_tests/gateway/test_user_preference.py
designs: []
design_note: 复用现有缓存锁保护已保存的条目，不改变持久化和公开契约。
---

# 较早的语言查询在保存完成后把本机缓存改回旧值

2026-12-28，Refs #121。影响企业版用户语言和 `__default__` 的后续读取，数据库记录本身未被回退。

## 复现与根因

1. 缓存未命中，暂停已取得 `zh` 的存储读取，或暂停已将 `zh` 写入数据库的首次创建返回。
2. 显式保存 `en`，核实库中及本机都是 `en`，再释放先前操作。
3. 在 `df081d333`，`_read_stored_language` 和 `_materialize_user_language` 成功后都直接 `put`。
   即使库中已是版本 2 的 `en`，下一次查询仍命中 `zh`。后台轮询的条目身份检查不覆盖这两条路径。

## 修复与回归

按[实施记录](../../features/F_20261228_2109_preference-cache-fill.md)在缓存内原子补空位。
不靠缩短 TTL 补救：命中时会续期，旧值仍可能继续被读取。
`test_late_cache_fill_preserves_explicit_save` 通过事件控制用户读、默认读和首次创建返回。
基线三例均在后续查询失败；修复后三例通过且没有额外查库。可控时钟另验迟到回填不续期。

临时 SQLite 库用 `USER_PREFERENCE_TABLE_DEF` 和 `DbPersistentBackend` 复现上述三种时序。
修复后通过已注册的企业 Web `locale.get_conf`、`locale.set_conf` 处理器和 Manager
`UserPreferenceDefaultService.upsert` 复测，旧请求仍返回 `zh`，独立查库与下次读取均为 `en`。
使用测试渠道，未连接真实网络、外部数据库或集群。缓存淘汰策略或存储等待边界变化时需重验。
