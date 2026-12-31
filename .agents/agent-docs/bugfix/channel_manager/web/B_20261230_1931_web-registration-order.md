---
id: B_20261230_1931_web-registration-order
title: 同一时钟刻度内的 Web 重连无法接收在途回复
type: B
author: mingo007
modules: [channel_manager/web]
files: [agent_gateway/channel_manager/web/web_connect.py, tests/unit_tests/gateway/test_web_channel_orphan_routing.py]
designs: []
design_note: 修复连接注册顺序误判，不改变 Web 协议或消息归属。
author_email: maoqiming1@huawei.com
---

# 同一时钟刻度内的 Web 重连无法接收在途回复

## 现象与根因

2026-12-30，在 `2616fd3d5` 上，Windows Python 3.11 的 `test_outbound_lifecycle.py`
中三条后继认领断言得到空 ID。将 `web_connect` 模块的单调时钟固定后，Python 3.11 和 3.14
均能复现：不论替代连接先注册还是原连接先注销，向旧连接发送 `chat.final` 都没有收件人。

两个不同连接首次注册的 `time.monotonic()` 可以相等。断连时补认领和注册时认领
都要求严格更晚，因而错过唯一的新连接。改成允许相等会让早已打开的窗口也符合条件；
在用例里等待时钟前进则会掩盖真实丢投。

## 修复与回归

首次注册按通道内序号排序，过期仍按时间判断。`test_same_tick_reconnect_delivers_only_to_unique_new_socket`
在真实注册和发送路径中加入先握手后绑定的旧窗口，检查两种时序均只投给后继，
同时有两个合格候选时不投递。三种情形修复前两败一过，修复后全部通过。
相关验证和边界见[实施记录](../../../features/F_20261230_1931_web-registration-order.md)。
