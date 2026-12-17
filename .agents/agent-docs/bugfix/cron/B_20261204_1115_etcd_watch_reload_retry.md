---
id: B_20261204_1115_etcd_watch_reload_retry
title: 恢复 etcd 定时任务监听的重载重试
type: B
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/cron]
files: [agent_gateway/cron/scheduler.py, tests/unit_tests/gateway/test_cron_etcd_store.py]
designs: []
design_note: 恢复此前的监听重试行为，沿用 etcd 存储已有的退避机制。
---

# 恢复 etcd 定时任务监听的重载重试

`c4856a5d0` 在调度器的监听回调里捕获了任务重载异常。etcd 的 `watch()` 依靠回调抛出的异常触发退避、重连和重新加载，回调只记日志会使监听器继续等待下一次变更。修复恢复了直接传递 `self.reload` 的调用方式。

`test_scheduler_retries_failed_reload_without_another_etcd_change` 在关闭 workspace 归属开关时启动真实调度器，用模拟 etcd 将任务从 09:00 改到 10:00，仅发送一次变更通知，并令此次重载抛异常。修复前测试等待重试超时，修复后监听器自行重试，调度队列里的推送时间从 09:00 更新到 10:00。覆盖范围是重载抛出异常后的恢复。
