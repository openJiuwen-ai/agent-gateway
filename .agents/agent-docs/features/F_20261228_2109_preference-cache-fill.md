---
id: F_20261228_2109_preference-cache-fill
title: 区分用户语言缓存回填与显式保存
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/config/user_preference
files:
  - agent_gateway/config/user_preference/cache.py
  - agent_gateway/config/user_preference/service.py
  - tests/unit_tests/gateway/test_user_preference.py
designs: []
design_note: 单模块修复缓存未命中后的回填，保留语言解析顺序、存储格式和接口。
---

# 区分用户语言缓存回填与显式保存

2026-12-28，Refs #121。企业 Web 的 `locale.get_conf` 与消息审核共用用户语言缓存。
[首次查询与初始化](F_20261219_1401_preference-insert-on-miss.md)解决的是数据库缺行时能否创建，
本次解决的是等待存储期间本机已有新条目时，旧请求能否回填。

## 决策

- `UserPreferenceCache.fill_miss` 在已有可重入锁内检查键并复用 `put`。读到有效行、
  创建冲突后的回读、首次创建成功都只补空位。缓存命中、按使用时间过期和轮询按条目身份刷新不变。
- 用户和 Manager 显式保存成功仍直接替换条目。服务层不分两步检查和写入，避免二者之间再有写入；
  不在存储等待期间持锁，不增加查询、每用户锁或历史版本表。
- 已发起的查询仍返回它解析出的语言。没有改变跨实例刷新机制，也不裁决两个显式写的先后。

## 验证

基于 `df081d333`，Windows、Python 3.14，`python -m pytest --no-cov` 运行
`tests/unit_tests/gateway/` 下的 `test_user_preference.py`、`test_app_web_handlers.py`、
`test_message_handler_security_review_language.py`、`test_config_poll_recovery.py`、
`test_poll_store_reads.py`、`test_config_poll_revision.py` 及 `tests/unit_tests/test_web_http.py`，
共 601 项通过。反向依赖守卫含测试无新增命中。
[故障记录](../bugfix/config/B_20261228_2109_preference-cache-fill.md)给出基线对照与 SQLite 复测范围。
