---
id: B_20261230_1329_websocket-callback-drain
title: 断连通知已结束但登记未移除时网关退出忙等
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files: [agent_gateway/southbound/data/websocket.py, tests/unit_tests/gateway/test_agent_client.py]
designs: []
design_note: 落实已有断连通知等待契约，修正同一组件内的任务终态判断，无新增接口或方案变更。
---

# 断连通知已结束但登记未移除时网关退出忙等

2026-12-30，Windows、Python 3.14.0，基线 `77a34a4bd`。见[连接规约](../../specs/southbound/S_04_websocket-connection.md)。

## 现象与根因

`_fire_disconnect_handler` 持有回调任务并用 `add_done_callback` 登记移除动作。
通知唤醒另一个协程后直接返回，后者可能在移除动作执行前调用 `disconnect()`。
此时任务已结束，但 `_drain_disconnect_tasks` 按集合成员判定还要等待。
如果 `gather` 和 `shield` 对已完成任务立即返回，则循环不再让出执行权，移除动作和同循环超时都无法运行。

## 决策与验证

沿用[断连通知任务所有权](../../features/F_20261225_1252_websocket-disconnect-callback-ownership.md)，
按 `done()` 排除已结束的通知，不取消或放弃未完成任务，不依赖固定延迟等移除动作执行。

- 单测 `test_disconnect_skips_finished_callback_before_its_done_callback_runs` 用事件控制唤醒。
  只在连接模块监测 `gather` 的入参，阻止旧实现卡住测试进程。基线检出已结束的任务再次进入等待。
- 独立进程用套接字替身让真实接收循环抛出 `ConnectionClosedError`。通知置位事件后直接返回；
  等待方确认集合里仍有已结束的通知，立即调用 `disconnect()`，再让出一轮检查集合为空。
  不替换 asyncio。基线首轮触发 3 秒进程看门狗，栈停在等待循环；候选 100 轮全部完成。
- 不保证业务回调本身永久阻塞时能退出。更换任务收尾方式、调度策略或 Python 版本后应重验上述时序。
