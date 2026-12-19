---
id: F_20261219_1401_preference-insert-on-miss
title: 复用用户语言偏好首次查询结果
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/config/user_preference
files:
  - agent_gateway/config/user_preference/service.py
  - tests/unit_tests/gateway/test_user_preference.py
designs: []
design_note: 单模块内部优化，沿用现有语言解析顺序、存储格式和唯一索引。
---

# 复用用户语言偏好首次查询结果

2026-12-19，Refs #121。企业 Web 的 `locale.get_conf` 和消息审核提示词均通过
`UserPreferenceService.get_language` 读取语言。本次记录首次读取与初始化的决策，
不改变缓存的过期和轮询规则。未找到该路径的独立 spec。

## 决策

- 缓存命中直接返回。查库后仅在明确缺行时保留可创建记录的存储实例。
  已有行的语言无效、读取出错或存储未注入时走默认语言，不把回退值写成用户偏好。
- 首次创建直接使用 `create`。再次查询并不能排除查询结束后有其它写入者；
  由 `user_id` 唯一索引裁决。创建异常后回读一次，本次仍返回已解析的语言，
  后续查询使用回读到的有效值。读不到有效值时不缓存，允许下次重试。
- 不用更新操作固化默认值，以免覆盖显式偏好。首次固化、主动新增及更新时
  行被删除后的重建共用记录构造逻辑，版本从 1 开始，首次创建和更新时间相同。

## 验证与边界

Windows、Python 3.14，使用仓库指定的 agent-core `c08d6f8a`。
在 `1c2f9934d` 上先运行新增断言，确认三处冗余查询。仅统计目标用户行的
`PersistentStore.get`，正常首次创建从 2 次降到 1 次，创建冲突从 3 次降到 2 次，
已有无效语言从 3 次降到 1 次。

在 `tests/unit_tests/gateway/` 下运行 `python -m pytest --no-cov`，选择
`test_user_preference.py`、`test_app_web_handlers.py`、
`test_message_handler_security_review_language.py`、`test_config_poll_recovery.py`
和 `test_poll_store_reads.py`，原基线 323 项通过，改动后 327 项通过。

另用临时 SQLite 库、`USER_PREFERENCE_TABLE_DEF` 和 `DbPersistentBackend`，
在首次创建前插入另一条相同用户的显式偏好。唯一约束阻止重复插入，独立查库
确认该用户只有一条记录，语言与扩展字段保留，下一次读取命中显式语言。
未覆盖 MySQL、PostgreSQL 和多进程压力场景；存储唯一性约束变化时需重验。
