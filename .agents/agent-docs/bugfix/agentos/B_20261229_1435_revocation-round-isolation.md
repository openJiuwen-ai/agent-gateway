---
id: B_20261229_1435_revocation-round-isolation
title: 吊销订阅旧轮回调迟到后继续处理过期记录
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/service.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_service.py
designs: [D-20261229-1429-revocation-round-isolation]
---

# 吊销订阅旧轮回调迟到后继续处理过期记录

## 现象与根因

2026-12-29，`cbbb61efe`，Python 3.14.0。通过公开订阅注入拒绝第一次取消的回调和替身流，
把清理等待缩短到 0.02 秒。第一轮在应用 Alice 的删除时挂起，Bob 的记录已排队。
停止再启动后第二轮快照没有 Bob。等新轮就绪再放开旧回调，旧任务仍标记 Bob 并通知调用方。
这是组件复现；默认装配只登记后台工作，没有证据说明默认回调发生过同一故障。

订阅只更换队列。旧应用任务仍持有它，返回后却在订阅对象上移除**新轮**的到达时间，
再消费自己的旧队列。旧快照同样能继续执行。读取任务也可能在取消后继续拉取消息。
此外，停止只发出取消请求，若存储层捕获取消后返回或改抛其他异常，主任务仍可应用快照或重试。

## 修复与回归

依据 [D-20261229-1429-revocation-round-isolation](../../designs/active/D-20261229-1429-revocation-round-isolation/design.md)
与 [S_02 第 5 章](../../specs/agentos/S_02_auth_revocation_subscription.md)，限时等待不能充当旧任务已退出的证明。
保留等待上限，独立持有每轮状态并在让出控制权后检查有效性。无限等待会阻止恢复，
只隔离计时也挡不住旧任务写跨轮账户标记。

`test_agentos_auth_revocation_service.py` 中用 `-k "late_watch_callback or late_snapshot_callback or late_reader or stop_wins or watch_exit_suppresses"` 选择：

- 停止再启动后，旧队列不得触发 Bob 的删除；让新轮回调阻塞、继续送进度并推进时钟，仍应检测到应用停滞。
- 旧快照回调越过自动重连才返回或报错。未处理的记录不得生效，沙箱不重复通知，迟到错误被收取且不改变新轮状态。
- 旧流取消后返回一条消息，读取任务必须退出，不能再向流请求下一条。
- 快照返回或报错、Watch 打开或退出时吞掉取消，均不能让订阅自行恢复。

8 项在原实现失败，修改后通过。不能撤销已进入的回调自行发起的操作；环境、回归和遗留见[实施记录](../../features/F_20261229_1435_revocation-round-isolation.md)。
