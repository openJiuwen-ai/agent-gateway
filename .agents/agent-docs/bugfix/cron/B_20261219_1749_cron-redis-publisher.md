---
id: B_20261219_1749_cron-redis-publisher
title: 定时任务直播的 Redis 发布任务在排空后退出
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/cron
files:
  - agent_gateway/cron/live_bus.py
  - tests/unit_tests/gateway/test_cron_live_bus.py
designs: []
design_note: 仅调整进程内串行发布任务的生命周期，不改变订阅接口和 Redis 协议。
---

# 定时任务直播的 Redis 发布任务在排空后退出

2026-12-19，Refs #121。

## 根因与处理

在两次连续的 `asyncio.run` 中复用一个 `CronLiveBus`，每次发布一帧再清理会话。
旧实现第一次排空后在 `Queue.get()` 等待，将队列绑定到即将关闭的事件循环。
第二次可以取出已有操作，却在再次等待时抛出 `RuntimeError`。仅重建任务不能解除队列绑定。

改用有界 `deque` 保存待处理的写帧和清理操作，满时仍丢最旧的待处理项。每批操作由同一个
任务串行处理，排空即退出，完成回调只释放对应任务。单帧编码失败沿用发布错误处理，后续清理仍能执行。
取消时不重试结果未知的在途写入，未开始的操作在下次入队时按原顺序继续。没有为每个循环创建独立的
发布通道，以免未处理的清理与新写入失序。适用范围是同一线程内依次运行的事件循环，不增加跨线程保证。

## 验证

Windows / Python 3.14，基线 `2b2c7483c`，使用模拟 Redis 客户端。运行 `test_cron_live_bus.py`、
`test_cron_scheduler.py`、`test_cron_etcd_store.py`、`test_cron_job_mode.py`、`test_etcd_client.py`、
`test_cron_factory.py`、`test_cron_store_fail_closed.py`、`test_cron_file_migration.py`、
`test_cron_migration_recovery.py` 以及 `test_app_web_handlers.py` 的两项 `test_run_notification_subscription_*`。

基线 340 项通过，日志有 66 条发布任务跨事件循环异常；修复后 344 项通过，此项异常为 0。
覆盖跨循环复用、阻塞时溢出、旧回调晚到、取消后继续、编码失败，以及突发 20 帧时最多一个在途写入。
两版均有一个独立的 `cron-ghost-cancel` 后台任务读取字典的 `payload` 属性失败，未修改调度器。
