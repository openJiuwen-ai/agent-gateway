---
id: B_20261229_2315_cron-replay-ownership
title: Cron 观看者退订后未结束的回放查询仍占用连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [cron]
files:
  - agent_gateway/cron/delivery/live_bus.py
  - tests/unit_tests/gateway/test_cron_live_bus.py
designs: []
design_note: 总线内部回放任务的所有权修复，沿用当前队列隔离规则。
---

# Cron 观看者退订后未结束的回放查询仍占用连接

会话直播启用 Redis 回放时，`subscribe()` 为每位观看者调度 `LRANGE`。即使最后退订已取消共享桥接，
读取仍会执行或继续占用连接直到返回或超时。读取后的队列检查能防止迟到结果进入新订阅，却不能释放连接。
因此退订时取消当前队列的回放任务，不修改共享桥接或全局超时。见[实施记录](../../features/F_20261229_2315_cron-replay-ownership.md)。

2026-12-29，Windows / Python 3.14.0，内置 `RedisClient` 和 redis-py 8.0.0，单连接池，
回环 TCP 端模拟 RESP，隔离共享桥接。先确认 `PING` 成功，服务端收到 `LRANGE` 后不回复，
调用 `unsubscribe()`，若已发出取消则等任务退出和原连接 EOF，再向同一客户端发 `GET`。
基线 `306231b8a` 10 次均无取消、旧连接未关闭、`GET` 抛 `MaxConnectionsError`；
候选 10 次均收到 EOF，后续 `GET` 在新连接返回预期值。实验结束后主动清理残留任务与连接。
这说明慢读期间的池占用可提前结束，并不表示基线永不超时，也不证明外部集群的取消时延。
