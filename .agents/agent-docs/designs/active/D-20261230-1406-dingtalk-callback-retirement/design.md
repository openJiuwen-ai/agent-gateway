---
id: D-20261230-1406-dingtalk-callback-retirement
title: 钉钉 SDK 回调停机准入设计方案
slug: dingtalk-callback-retirement
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: channel
modules: [channel_manager/im_platforms/dingtalk]
scope: 钉钉 SDK 处理器注册、入站准入、停机排空与重新注册
type: D
files: []
---

# 钉钉 SDK 回调停机准入设计方案

## 背景与目标

`OptionalChannels` 在配置替换和退出时停止旧实例。锁定的 `dingtalk-stream` 0.24.3
为收到的帧单独创建 `background_task`。停止流任务并不能证明 SDK 不再调用旧处理器。
`DingTalkChannel.stop` 等待自己的后台任务后，还要异步关闭 WebSocket、SDK 和 HTTP。
在最后一次检查任务集合之后到达的消息，或此时完成下载的消息，仍可能被派发到宿主。

目标是撤销旧处理器发起新工作的资格，保留正常消息的非阻塞 ACK、群生命周期的宿主确认、
既有任务的有限取消等待与依赖关闭顺序。不接管 SDK 自建任务，也不撤回已开始的宿主副作用。

## 方案与取舍

方案 A：每轮注册使用独立的入站状态，包含准入标志和普通消息的有限去重集合。
渠道负责关闭，消息和群事件处理器捕获注册时的状态。SDK 内部断线重连仍使用同一注册和去重记录。
应用层重建实例原本即使用新的记录；同对象停止后重新注册也开始新一轮，允许先前因停机未派发
的附件重投。不同注册之间不承诺去重，已完成的普通消息也可能被重投。

方案 B：只在关闭 HTTP 后再扫一次任务集合。不能排除已完成副作用和更晚的回调。
只看 `_running` 也不能识别重新注册后的旧处理器，且实例构造与 SDK 启动是不同阶段。

## 详细设计

```mermaid
sequenceDiagram
    participant S as 已注册处理器
    participant C as 钉钉渠道
    participant H as 宿主
    S->>C: 检查本轮准入
    opt 普通附件
        S->>C: 等待下载
    end
    C->>C: stop 首次等待前关闭本轮准入
    C->>C: 取消流和已登记任务，再关闭依赖
    S->>C: 迟到回调或下载后复查
    C-->>S: 本轮已关闭，返回系统异常 ACK
    Note over S,H: 不再派发到宿主，不发送附件错误提示
```

- `DingTalkChannel` 初始允许已有的直接调用。初始化新 SDK 处理器前撤销旧状态并创建新状态；
  `stop()` 在第一次等待前撤销准入，重复停止不重新开放。直接 `enqueue_persistent_event`
  在已停止时不创建任务。所有检查与登记均在同一事件循环，二者之间不增加等待点。
- `DingTalkHandler.process` 在去重、下载和 JM 分流前检查；普通消息完成异步下载后、附件落盘
  异常提示前再检查。拒绝时返回 `STATUS_SYSTEM_EXCEPTION`，不把未接收的消息确认为成功。
  `DingTalkGroupEventHandler` 仍忽略无关事件，订阅的有效类型在调用宿主前检查；
  已开始的群事件继续依赖原宿主结果和超时，不因停机改写已获得的结果。
- 既有后台集合只负责已登记任务，停止后不再接收新任务，一次快照即可有限等待。
  超时再次请求取消并告警，保留对拒绝退出任务的原有限制，不阻塞后续关闭。

## 验收与交接

1. V1：从实际注册的 SDK 处理器送入普通和 JM 消息。在停止等待、关闭依赖和停止后，
   不得创建任务或转发，重建后只有新处理器可用。活动期保留白名单和消息去重。
2. V2：暂停附件下载，停止并重建后再让旧下载完成或抛出落盘异常。旧回调不转发、不回发提示，
   新注册可接受相同消息 ID。
3. V3：群事件在旧处理器不能触发新宿主调用，活动期确认语义与无关事件不变；
   已接收的宿主工作与普通后台任务仍按各自策略退出。
4. V4：覆盖停止期间重入排队、取消超时、可选渠道启停及依赖守卫。同步原停机记录、
   渠道规约和中英文生命周期说明。无需数据迁移，可整项回退。

2026-12-30：按用户对后续方案的持续授权采用 A。无独立人工评审结论，无待决依赖。
SDK 是否能在连接关闭前送出 ACK、平台是否重投均不由网关保证。
