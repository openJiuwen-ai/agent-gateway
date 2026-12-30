---
id: D-20261229-2304-web-cron-live-response
title: Web Cron 直播响应持有订阅设计方案
slug: web-cron-live-response
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-29
updated: 2026-12-29
approved-date: 2026-12-29
domain: channel
modules: [channel_manager/web]
tags: [cron, sse]
scope: Web 运行通知和定时会话直播的单响应订阅与退订
type: D
files: []
---

# Web Cron 直播响应持有订阅设计方案

## 背景与范围

企业 HTTP 面通过 `register_web_http_api_routes` 挂载运行通知和会话直播。两条路由鉴权后订阅
`CronLiveBus`，但只在正文生成器的 `finally` 退订。Starlette 先发送响应头再迭代正文。
如果发送头失败，生成器从未进入；如果发送正文失败，生成器可能悬停在 `yield`。
此时队列仍能收到消息，最后一个观看者离开时共享 Redis 监听也可能无法停止。

目标是让进入 ASGI 调用的响应在退出时释放自己的订阅，不依赖异步生成器回收。
不改变门禁、元信息查询、非定时会话、总线扇出、回放过期和 Redis 协议。

## 约束与取舍

采用 A：两条路由共用一个私有流式响应，仍在构造时同步订阅。代价是每个响应持有一个释放动作，
直接消费正文的调用方仍须结束或关闭已启动的迭代器。无待决选项。

不采用 B（首轮正文迭代才订阅）：在发送响应头期间，运行通知不回放，会丢消息；
会话直播也会把新帧误标为回放。只加响应后台任务同样不足，发送异常可以跳过后台任务。
若框架将来保证异常退出也运行收尾，才考虑去掉响应封装。

## 详细设计

```mermaid
sequenceDiagram
    participant H as Web 路由
    participant R as 直播响应
    participant B as CronLiveBus
    participant S as ASGI 发送端
    H->>R: 鉴权通过，传入订阅键和流类型
    R->>B: subscribe
    B-->>R: 独立队列
    R->>S: 发送响应头
    opt 发送成功且连接仍在
        B-->>R: 回放或实时帧
        R->>S: 输出 SSE 正文
    end
    R->>B: 正常或异常退出，仅退订此队列一次
```

`channel_manager/web/web_http_routes.py` 新增 `_CronLiveResponse(StreamingResponse)`：

- `__init__(self, request: Request, key: str, *, stream: Literal["runs", "session"]) -> None`。
  初始化 SSE 响应，订阅成功后立即绑定原总线、键与队列的同步退订动作，无中间等待。
  运行通知键来自认证身份与应用，`replay=False`，先发 connected，再用 `event_id` 输出
  `cron.run.updated`。定时会话键来自通过元信息校验的会话，`replay=True`，保留原事件名和 `live_replay`。
- 正文为异步字符串生成器。两种流共享断连检查、15 秒空闲保活和队列等待；保留原 SSE 编码及响应头。
  生成器退出时执行同步清理，兼容直接迭代和 `aclose()`。
- `async __call__(self, scope: Scope, receive: Receive, send: Send) -> None` 委托父类处理
  两种 ASGI 断连路径，在 `finally` 执行同一清理。使用响应独有的 `ExitStack` 弹出回调，
  不因重复退出再退订，不吞发送异常或取消。最后一位观看者离开时仍由总线决定取消桥接。

## 影响与兼容

两条路由仅替换成功的 Cron 流分支；拒绝和非 Cron 分支在创建响应前返回。
不增加逐帧 RPC、锁、队列或额外转发协程。沿用 `CronLiveBus.subscribe/unsubscribe`，
不修改公开接口或存储，无需迁移。单提交回退恢复原两处生成器管理方式。
无既有直播响应专项 spec，实施及故障证据分别写入 F/B。

## 验证设计与通过条件

| 场景 | 入口和控制条件 | 通过条件 |
| --- | --- | --- |
| V1 首部中断 | 两条 FastAPI 路由，模拟 Redis 已监听再令发送头失败或取消 | 失败向外传播，本响应队列移除，最后一个监听收到取消 |
| V2 正文中断 | 发送头期间发布，收到数据帧时中断发送 | 新帧不遗漏、不误标回放，退出即退订 |
| V3 多观看者 | 同键另有队列，关闭其中一条流 | 只移除对应队列，另一位仍可接收 |
| V4 常规与兼容 | 直接读取、关闭、正常断连，回归鉴权、隔离和回放 | 每个订阅只释放一次，拒绝不订阅，帧和已认证身份不变 |

## 限制与交接

不支持手动构造响应后既不调用 ASGI 也不消费正文；不改变总线内尚未完成的 Redis 回放读取，
同步退订也不等同于网络连接已关闭。若 Starlette 改变响应调用或总线改为异步退订，需要重验。

2026-12-29：按用户已明确的后续方案持续授权，采用 A 交给 `jw-dev`，不代表逐项人工评审或验收。
本决定独立于 `F_20261223_0007_web-http-outbound-release` 的请求出站释放，不替代其约束。
