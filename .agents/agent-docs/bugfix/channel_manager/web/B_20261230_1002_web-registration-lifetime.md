---
id: B_20261230_1002_web-registration-lifetime
title: Web 消息循环前中断遗留路由和写任务
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files: [agent_gateway/channel_manager/web/web_connect.py, tests/unit_tests/channel/test_web_revocation_gate.py]
designs: [D-20261230-0956-web-registration-lifetime]
---

# Web 消息循环前中断遗留路由和写任务

## 现象与根因

2026-12-30，在 `5b969c461` 通过 `handle_connection` 建立主连接。分别让扩展连接策略、欢迎消息出站拦截和连接钩子等待，取消连接任务后，`ws_by_id` 均仍返回原连接，仍有一条逻辑路由、未结束的写任务和队列。后两种场景中吊销登记一次、注销零次。钩子取消时只收到 `connected`。令上报器抛错也会遗留已取得的账户引用。

注册时路由和写任务已经生效，原 `finally` 却从消息循环才开始。显式拒绝分支能注销，取消或异常不会经过这些分支；外层关闭传输无法代替路由注销。

## 决策与回归

按 `D-20261230-0956-web-registration-lifetime` 将释放责任配对到首次注册。既不逐个等待点捕获取消，也不对所有中断无条件上报断连：扩展拒绝未取得引用，账户拒绝时索引已自行释放，连接尚未上报时也不应通知断连。沿用账户吊销规约 4.2a、4.2b，不另设通用规则。

`test_web_revocation_gate.py` 的 `test_cancellation_before_the_message_loop_releases_the_connection` 和 `test_connect_report_failure_releases_resources_without_reporting_disconnect` 在基线分别因物理映射和引用残留失败，修复后四例通过。测试由事件控制时序，先观察真实写任务，再核对结束状态和事件顺序。环境、双连接验证、既有失败与重验边界见 [实施记录](../../../features/F_20261230_1002_web-registration-lifetime.md)。未改变排空期间再次取消的语义。
