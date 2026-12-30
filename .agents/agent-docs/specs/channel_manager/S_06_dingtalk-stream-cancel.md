---
id: S_06_dingtalk-stream-cancel
title: 钉钉 Stream 任务取消规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/im_platforms/dingtalk]
files: [agent_gateway/channel_manager/im_platforms/dingtalk/dingtalk_connect.py]
---

# 钉钉 Stream 任务取消规约

最近一次修订日期：2026-12-30。关联[实施记录](../../features/F_20261230_1429_dingtalk-stream-cancel.md)。

## 归属与不变量

- `DingTalkChannel.start()` 为本次 SDK 流创建监督任务。应用管理启动任务和运行状态，
  不负责识别第三方的重连退避。未停机时的 SDK 失败须沿启动任务向宿主传播。
- 取消启动任务和调用 `DingTalkChannel.stop()` 必须由同一监督任务处理 SDK 取消。
  已请求取消不等于已经退出。SDK 仍在等待时允许补发取消，重复请求不得延长本次预算。
- 事件循环可调度时，监督任务为流取消提供 5 秒等待预算。SDK 已结束则读取结果；
  仍未结束则告警，观察迟到异常。`stop()` 等监督任务收尾后继续排空回调和关闭依赖。
  等监督任务期间收到的外部取消延迟到清理后传播，不延长 SDK 的退出预算。监督任务的失败须读取并记录类型。
  单独取消启动任务不能代替 `stop()` 释放其他资源。

## 限制与验证

超时不能强制终止第三方协程或同步建连；上述预算不含回调排空、连接关闭和 SDK 派生任务。
只约束本渠道的流生命周期，不改变其他渠道的停机协议。
回归入口为 `test_persistent_dingtalk_transport.py` 的 `test_stream_shutdown_*` 和
`test_optional_channels_lifecycle.py` 的 SDK 启动失败用例。
见[故障记录](../../bugfix/channel_manager/B_20261230_1429_dingtalk-stream-cancel.md)。
