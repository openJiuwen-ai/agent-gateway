---
id: F_20261219_1709_cron-replay-expiry
title: 定时任务直播按到期顺序回收空闲回放
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/cron
files:
  - agent_gateway/cron/delivery/live_bus.py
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

## 2026-12-28：仅接收远端帧的副本

`CronLiveBus` 已位于 `cron/delivery/live_bus.py`。没有本地发布时，Redis 直播与回放仍可建立会话去重窗口。
最后退订时把这类窗口纳入同一过期索引。不能立即删除，否则短时间重连会重复接收回声；
也不为远端帧额外复制本地回放。原有单调时钟、续期顺序和按需清理不变。
Redis 回放读取返回后按原队列确认订阅，避免已退订队列改变新订阅者的去重结果。见[故障记录](../bugfix/cron/B_20261228_2146_cron-remote-replay-expiry.md)。

Windows / Python 3.14，在 `974299ddd` 及本次工作区运行 `python -m pytest --no-cov`，
选择 `test_cron_live_bus.py`、`test_cron_scheduler.py`、`test_web_http_user_plane.py` 以及
`test_app_web_handlers.py` 的 Cron 直播元数据和两组运行通知订阅用例。基线 295 通过、候选 297 通过，
两侧仅 `test_reload_ghost_remote_cancel_tracked_without_blocking_reload` 在 `reload()` 返回后
立即检查后台取消已启动的断言失败。候选直播总线 26 项全部通过；另用默认与立即执行任务工厂核对快速回放。
未连接真实 Redis 集群；订阅注册、远端回放时序或 TTL 变化后须重验。
