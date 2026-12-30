---
id: F_20261229_2315_cron-replay-ownership
title: Cron 直播按订阅队列持有 Redis 回放查询
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [cron]
files:
  - agent_gateway/cron/delivery/live_bus.py
  - tests/unit_tests/gateway/test_cron_live_bus.py
designs: []
design_note: 仅在总线内部配对现有回放读取与退订，不改调用方式、回放范围或帧格式。
---

# Cron 直播按订阅队列持有 Redis 回放查询

## 决策

`CronLiveBus` 原本只为未完成的回放保存队列去重窗口。现在用同一张按队列索引的表
`_pending_replays` 持有查询任务和窗口，完成回调一并移除。一个队列只在新订阅时创建一次。
退订先核实会话及队列并摘除，只取消该队列的读取。同步退订不等待网络；重复或错键退订不取消其他读取。
未启用回放、无 Redis、无运行循环或查询立即完成时不建记录。每个未完成查询多持有一个任务引用，
实时投递仍只查本队列的窗口，不扫描其他会话。

不能等到最后一位观看者离开再一起取消：读取属于单一队列，与按会话共享的桥接不同。
取消请求不保证对方中止，保留[既有过期与迟到隔离](F_20261219_1709_cron-replay-expiry.md)中的
读取后成员检查。回归替身刻意忽略取消并返回迟到帧，确保旧队列仍不能压掉新观看者的帧。

## 验证与限制

2026-12-29，Windows、Python 3.14.0、agent-core `386ec418`，比较 `306231b8a` 与本项候选。
`pytest --no-cov tests/unit_tests/gateway/{test_cron_live_bus,test_redis_keys,test_web_http_user_plane,test_app_web_handlers,test_cron_scheduler}.py -k 'not test_reload_ghost_remote_cancel_tracked_without_blocking_reload'`：
基线 701 通过、候选 703 通过。两侧均排除一个独立的重载时序用例。新增两例在基线均失败，候选通过。

另用默认及立即执行任务工厂，各执行 10 次快速回放和 10 次在途取消，检查帧标记、错键隔离和最终无挂起记录。
连接池实验证据见[故障记录](../bugfix/cron/B_20261229_2315_cron-replay-ownership.md)。
未运行全仓或真实 Redis 集群。忽略取消的客户端仍要等查询返回才释放记录；若改为共享读取或复用队列须重验。
