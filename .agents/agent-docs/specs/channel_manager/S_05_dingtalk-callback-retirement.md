---
id: S_05_dingtalk-callback-retirement
title: 钉钉 SDK 回调准入与停机规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py]
---

# 钉钉 SDK 回调准入与停机规约

最近一次修订日期：2026-12-30。[实施依据](../../features/F_20261230_1409_dingtalk-callback-retirement.md)和
[复现证据](../../bugfix/channel_manager/B_20261230_1409_dingtalk-callback-retirement.md)。

## 入站不变量

- I-1：渠道在 `stop()` 第一次等待前撤销本轮 SDK 注册的入站资格。重新注册使用新状态，
  不得重新开放旧处理器。普通消息 ID 在同一注册内有限去重，SDK 内部传输重连不重置；
  不保证跨注册去重。准入判断与任务登记在同一事件循环完成，中间若有等待必须复查。
- I-2：已停用处理器不能新建普通或 JM 投递。旧附件下载结果不能启动转发或落盘错误回复。
  这些回调返回 SDK 系统异常（500），不承诺平台重投。直接 `enqueue_persistent_event`
  在停机后忽略输入。活动期的消息选择、权限、去重及非阻塞 ACK 规则不变。
- I-3：停用后不再将新的订阅群事件送往宿主，返回 500；无关事件仍忽略。
  已经请求宿主确认的事件仍依原结果、失败或超时生成 ACK，不因停机提前确认或改写结果。
- I-4：停止时先撤销准入，再取消流任务，取消并有界等待已登记的后台消息任务，
  随后关闭 WebSocket、SDK 和 HTTP。超时仍未退出的消息任务再次请求取消并记录告警，
  不保证强制终止。SDK 自建任务和已经发生的外部副作用不在该集合内。

验证入口：`tests/unit_tests/gateway/test_persistent_dingtalk_transport.py`（I-1、I-2、I-4），
`test_dingtalk_lifecycle_delivery.py`（I-3）与 `test_optional_channels_lifecycle.py`（装配退出）。
