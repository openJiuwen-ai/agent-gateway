---
id: D-20261230-1417-dingtalk-stream-cancel
title: 钉钉 Stream 任务取消归属设计方案
slug: dingtalk-stream-cancel
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
domain: channel
modules: [channel_manager/im_platforms/dingtalk]
tags: [dingtalk, shutdown]
scope: DingTalkChannel 内部的 SDK 流任务取消与等待
related: []
type: D
files: []
---

# 钉钉 Stream 任务取消归属设计方案

## 背景、目标与范围

停止一个已连接的钉钉实例时，`OptionalChannels._stop_channel` 会取消启动任务。
全停时先等启动任务，配置移除时并行调用 `channel.stop()`。目前两者均可直接取消 SDK 任务。
`dingtalk-stream` 0.24.3 的 `DingTalkStreamClient.start()` 在收包期间把取消当作网络错误，
退出连接上下文后再等待 10 秒重连。第一次取消并不代表退出，同一轮调度连续取消也可能只投递一次。
现状依赖外层 5 秒超时触发下一次取消；直接 `stop()` 同样依赖 `wait_for` 超时。

目标是让渠道主动中断停机后的重连等待，给配合退出的 SDK 留出清理机会，并约束拒绝取消时的等待。
不改变全局超时、普通网络重连、入站回调与 ACK、运行记录归属或第三方代码。

## 约束、假设与待决问题

SDK 没有独立的停止接口；取消经由事件循环投递。假定事件循环可调度，SDK 退避仍可取消。
本方案不保证中断同步 `open_connection()`，也不接管 SDK 自行派生的保活和消息任务。无待决项。

## 总体方案与设计取舍

**关键决策 A**：`DingTalkChannel` 为每次启动保留一个流监督任务。应用只需取消启动任务，
直接 `stop()` 也只请求同一个监督任务退出；只有监督任务向本次 SDK 任务发送取消。
代价为每个活动实例增加一个任务，不增加逐消息操作。

**替代方案 B**：缩短 `OptionalChannels` 通用超时。会打断其他渠道的正常收尾，无法覆盖直接停止，
也无法约束 `wait_for` 为等待取消传播而延长的时间。SDK 提供可等待的停止接口后应重评 A。

```mermaid
sequenceDiagram
    participant O as 启动任务或直接 stop
    participant S as 渠道流监督任务
    participant C as SDK start
    O->>S: 请求取消
    S->>C: 取消并限时等待
    opt SDK 进入重连退避
        S->>C: 再次取消
    end
    C-->>S: 完成或取消
    S-->>O: 结束等待（超限则告警）
    Note over O: stop 继续排空后台任务并关闭依赖
```

## 详细设计

1. `DingTalkChannel.start(self) -> None` 仍异步校验配置并装配客户端。`_stream_task` 改为持有
   本实例的监督任务；取消尚未运行的监督任务时不创建 SDK 协程。
2. 内部异步 `_run_stream(self) -> None` 创建并持有实际 SDK 任务，以 `asyncio.wait` 等待，
   让取消先交给监督任务，由监督任务显式读取 SDK 结果。正常返回或抛错沿原路径到启动任务，
   由宿主维护 `FAILED` 和 `last_error`。
3. 监督任务收到取消后，以单调时钟设置一次 5 秒截止点。立即取消 SDK，用 `asyncio.wait` 给它
   约 100 毫秒退出；未退出才再次取消并逐次延长间隔，每次等待不超过剩余预算。重复请求不重置截止点。
   已取消按正常停机处理，已失败读取异常。超限告警并观察迟到异常，不无限等待或断言 SDK 已退出。
4. 异步 `stop(self) -> None` 按原顺序标记停止，向仍运行且未收到取消的监督任务发出请求，
   等监督收尾后释放引用，随后沿用后台任务、WebSocket、SDK 和 HTTP 关闭流程。重复停止不重建任务。

## 影响面与实施设计

只改 `dingtalk_connect.py` 和钉钉生命周期回归。应用层仍通过原接口装配，无配置、消息、
存储、导出或跨模块契约迁移。`F_20261225_1328_dingtalk-stop-task-drain` 的回调排空决定仍有效；
本次独立处理其范围外的流任务。实施及故障证据在新 F、B 中维护。

## 验证设计与通过条件

| 场景 | 入口与观察点 | 通过条件 |
| --- | --- | --- |
| V1 正常收包中停止 | 已连接后全停、移除配置、直接停止；替身以事件模拟退避，再用本地 WebSocket 和锁定 SDK 对照 | 首次取消进入退避后主动退出，不等通用超时，无二次建连，HTTP 最后关闭 |
| V2 重复取消与拒绝退出 | 让启动任务取消与直接停止交叠；缩短测试预算，SDK 持续拒绝取消后主动释放 | 等待有界、仍关闭资源，迟到失败有消费者 |
| V3 兼容性 | 可选渠道真实装配、SDK 启动失败、缺依赖、入站任务排空 | 失败记录和清理顺序保持，正常退出不误报异常 |

## 设计风险与已知限制

补发取消可能打断耗时的连接退出握手，保留 `stop()` 显式关闭 WebSocket 的兜底。
持续拒绝取消的第三方协程仍可能运行，等待上限只约束流任务收尾，不代表整个渠道停机时间。

## 按日期记录的评审与设计修订

2026-12-30：按用户对后续方案及开发交付的持续授权选 A，交 `jw-dev` 按 V1 至 V3 实施。
无独立人工评审记录。

2026-12-30：细化等待机制。Python 3.14 的 `shield` 会为取消后仍运行的任务注册额外异常日志，
改用不传递取消的 `wait`，保持单一异常观察入口和原验收范围。
