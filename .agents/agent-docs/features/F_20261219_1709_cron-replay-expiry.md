---
id: F_20261219_1709_cron-replay-expiry
title: 定时任务直播按到期顺序回收空闲回放
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/cron
files:
  - agent_gateway/cron/live_bus.py
  - tests/unit_tests/gateway/test_cron_live_bus.py
designs: []
design_note: 仅调整进程内回放缓存的过期索引，订阅、TTL 与 Redis 契约不变。
---

# 定时任务直播按到期顺序回收空闲回放

2026-12-19，Refs #121。首次记录 `CronLiveBus` 空闲回放的过期索引决策。

## 决策

原先每次发布或订阅都复制并检查所有空闲会话的截止时间。同一总线的 TTL 固定，
使用单调时钟，因此续期顺序就是到期顺序。无订阅时收到新帧或最后一个订阅者离开时，
把会话移到有序字典尾部；订阅时取消到期。清理只需移除已到期的前缀及对应的去重记录。

不用每帧向堆追加截止时间，避免高频更新留下大量失效条目。自然过期只清理本地状态，
显式清空仍排队删除 Redis 回放。若引入不同会话的独立 TTL，必须重新验证顺序假设。

## 验证

Windows / Python 3.14，基于 `c7a957059`。固定单调时钟，预置 2,000 个无人订阅的会话，
向同一会话追加 100 帧，对截止时间迭代计数：从 200,000 次降至 100 次，两版均保留 2,000 个会话、目标会话 101 帧。

`python -m pytest --no-cov -q` 运行 `tests/unit_tests/gateway/` 下的 `test_cron_live_bus.py`、
`test_cron_scheduler.py` 以及 `test_app_web_handlers.py` 的两项 `test_run_notification_subscription_*`：
220 项通过。覆盖续期换序、同时到期、最后退订、主动清空后复用、到期后同帧重发和 SSE 订阅。未连接真实 Redis 集群。
