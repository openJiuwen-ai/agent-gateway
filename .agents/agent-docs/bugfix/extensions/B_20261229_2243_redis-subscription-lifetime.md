---
id: B_20261229_2243_redis-subscription-lifetime
title: 订阅或退订中断后 Redis 连接未归还
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/redis]
files: [agent_gateway/extensions/redis/redis_client.py, tests/unit_tests/extensions/test_redis_subscription.py]
designs: []
design_note: 在内置客户端内修正已有订阅资源的释放边界，不修改 Redis 或实时流契约。
---

# 订阅或退订中断后 Redis 连接未归还

2026-12-29，Refs #121。最后一个 Cron 实时流订阅者离开时，`CronLiveBus.unsubscribe()` 取消会话桥接。
如果 `RedisClient.subscribe()` 已通过 PubSub 取得连接，正等待发送 SUBSCRIBE，旧实现还未进入
`finally`。发送异常同样跳过清理。另一个窗口是已进入 `finally` 但在 UNSUBSCRIBE 被取消，
此时 `CancelledError` 不会被普通异常处理捕获，后面的 `aclose()` 也不会执行。

## 复现与决策

基线 `306231b8a`，redis-py 8.0.0 的异步 `Redis`、`PubSub` 和 `ConnectionPool(max_connections=1)`。
用连接子类替换网络操作，在发送 SUBSCRIBE 时通过最后退订取消桥接，或直接注入发送异常；
在收到一条消息后关闭迭代器并在 UNSUBSCRIBE 期间取消；对照组在正常监听时取消桥接。
任务退出后调用同一池的 `get_connection()`。前三组各 10 次均报 `MaxConnectionsError`，对照组 10 次可再借。

资源由创建 PubSub 的客户端负责。将关闭保护范围扩到首次订阅之前，成功后才退订；
不要让桥接访问客户端内部连接，也不要向未成功订阅的频道补发退订命令。
修正后 40 次均能再借到连接且读超时为原值。范围及限制见[实施记录](../../features/F_20261229_2243_redis-subscription-lifetime.md)。
