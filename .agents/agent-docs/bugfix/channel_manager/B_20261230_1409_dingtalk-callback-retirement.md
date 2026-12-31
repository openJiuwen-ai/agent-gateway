---
id: B_20261230_1409_dingtalk-callback-retirement
title: 钉钉任务排空后旧 SDK 处理器仍能发起宿主投递
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py, tests/unit_tests/gateway/test_persistent_dingtalk_transport.py, tests/unit_tests/gateway/test_dingtalk_lifecycle_delivery.py]
designs: [D-20261230-1406-dingtalk-callback-retirement]
---

# 钉钉任务排空后旧 SDK 处理器仍能发起宿主投递

`77a34a4bd` 上，模拟 HTTP 关闭期间抵达的消息，普通和持久入站各在 `stop()` 返回后留下一个任务并调用宿主。
SDK 为接收的帧另建任务，渠道只能排空已登记的转发任务，不能通过多扫几次集合收回未到达的回调。
此外，排空期间新排队的任务可能先执行宿主逻辑，再收到取消。

方案 D-20261230-1406-dingtalk-callback-retirement 将准入与普通消息去重绑定本轮 SDK 注册。
详细规则见 [S_05](../../specs/channel_manager/S_05_dingtalk-callback-retirement.md)。

2026-12-30，Windows / Python 3.14，六项复现用例在旧生产代码上全部失败。另在同一渠道停止后重建
SDK 客户端，给旧、新客户端先后送入相同的 20 个普通或 JM 消息，各自调用真实 SDK 0.24.3 的
`route_message`，用模拟 WebSocket 接收 ACK JSON，逐条比对 `messageId`，用替身计数宿主调用。

| 消息 | 基线旧 / 新处理器宿主调用 | 候选旧 / 新处理器宿主调用 |
| --- | --- | --- |
| 普通 | 20 / 0（旧处理器抢先去重） | 0 / 20 |
| JM | 20 / 20（重复派发） | 0 / 20 |

基线两侧均为 200；候选旧处理器返回 500，新处理器返回 200。此处验证的是本地编码和派发，
不代表真实断连时 ACK 可达。回归及限制见 [实施记录](../../features/F_20261230_1409_dingtalk-callback-retirement.md)。
