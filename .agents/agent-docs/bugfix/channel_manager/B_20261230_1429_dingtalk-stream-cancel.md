---
id: B_20261230_1429_dingtalk-stream-cancel
title: 钉钉 Stream 在取消后等待重连导致停机耗尽超时
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py]
designs: [D-20261230-1417-dingtalk-stream-cancel]
---

# 钉钉 Stream 在取消后等待重连导致停机耗尽超时

## 现象与根因

`OptionalChannels` 取消正在等待 SDK 的启动任务，取消直接传到 SDK 0.24.3 的收包循环。
SDK 退出 WebSocket 上下文后捕获 `CancelledError`，转入 10 秒退避。配置移除时并行的
`stop()` 可能在连接退出期间再次取消，仍由同一异常处理器接收。全停和直接停止则要等
`wait_for` 超时才再次投递取消。被等待者持续拒绝取消时，`wait_for` 还会继续等对方退出。

## 决策与回归

依据 `D-20261230-1417-dingtalk-stream-cancel`，取消重试与截止点由渠道持有。
只缩短宿主超时无法覆盖直接停止；连续调用两次 `cancel()` 也不能保证第二次进入退避期。
用事件阻塞收包和退避，并在连接退出时让出一次调度，避免替身跳过真实窗口。
在 `77a34a4bd` 上叠加新测试，取消启动、直接停止、二者交叠和持续忽略取消均有任务未结束。
初版使用 `shield` 时，Python 3.14 会把超时后的异常交给循环再次输出；
最终用 `wait` 和显式结果观察，测试同时检查超限后 HTTP 可关闭、迟到异常不重复上报。

适用边界见 [S_06](../../specs/channel_manager/S_06_dingtalk-stream-cancel.md)；
真实 SDK 配合本机 WebSocket 的同输入对照和重验条件见
[实施记录](../../features/F_20261230_1429_dingtalk-stream-cancel.md)。未连接真实钉钉服务。
