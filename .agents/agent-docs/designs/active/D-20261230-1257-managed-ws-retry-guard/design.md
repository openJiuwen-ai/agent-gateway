---
id: D-20261230-1257-managed-ws-retry-guard
title: 托管 WebSocket 按建连尝试校验重试资格
slug: managed-ws-retry-guard
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: routing
modules: [southbound/data, southbound/orchestration/managed]
scope: 实例退役或连接池清空后不再为已失效的建连尝试发起握手
type: D
files: []
---

# 托管 WebSocket 按建连尝试校验重试资格

## 场景与取舍

托管实例状态变为 running 后，入口代理仍可能返回 502、503 或 504。连接池在首次握手前和发布连接前
检查建连尝试，中间的冷启动重试却不会复查。`close` 或 `close_all` 移除旧尝试后，原请求仍可能
反复向已退役的目标握手。发布前的拦截可以阻止缓存旧连接，却无法撤回这些网络请求。

采用 A：沿用 `ManagedWebSocketPool.get` 向连接函数传入的校验回调。连接池认定是否仍为原尝试，
托管客户端通过 `AgentManager.is_current` 判断运行实例。两者均有效才能重试。
方案 B 直接取消建连所在任务会取消调用方的单次请求或流消费者，改变错误语义。
仅按实例 ID 查询则无法区分同名的新旧尝试。无新的生命周期状态或待决事项。

## 调用关系与边界

```mermaid
flowchart LR
    F[可重试的握手错误] --> D[断开失败连接并退避]
    D --> V[复查原尝试和运行实例]
    V -->|仍有效| C[创建下一个连接并握手]
    V -->|失效| E[沿用退役异常和原有失败清理]
    C -->|成功| P[发布前再次校验]
    C -->|可重试| F
```

- `ManagedAgentClient._get_ws_client` 仍在等待环境就绪后校验。通过 `_connect_ws_until_ready`
  把同一回调传给 `ManagedWebSocketPool.connect_until_ready`，新增内部关键字参数
  `validate_retry: Callable[[], Awaitable[None]] | None`，未绑定尝试的直接调用保持原行为。
- 重试在上次退避完成后、分配新连接前校验。异步实例校验可能让出执行权，恢复后须再核对尝试身份。
  校验异常不进入网络错误的重试分支。仅在真正重试时增加一次运行实例检查，不对每帧或缓存命中增加检查。
- 保留原有首次连接合并、失败连接断开、发布校验、等待者取消、追踪归属及有效目标的退避与重试策略。
  `close` 和 `close_all` 不等待原业务任务。同步 `S_02_adx-managed-client`，无协议或数据迁移。

## 验证条件与限制

| 入口 | 预期 |
| --- | --- |
| V1 单次和流式请求 | 本机 WSS 首次握手阻塞并返回 503，期间关闭单实例或整个客户端。对端只收到一次握手，无业务帧，原调用报告退役 |
| V2 校验让出执行权 | 校验期间撤销原尝试并发起同名替换，旧尝试不能发起下一次握手、影响替换连接或其等待者 |
| V3 正向对照 | 未失效的目标能在相同错误后成功重试，既有并发合并、追踪、取消与断开回归保持 |

不主动中止已发起的握手、环境探测或退避睡眠；不改变实际业务帧的转发及重放策略。
方案限单事件循环内由托管连接池登记的尝试，不扩展到底层连接内部的重连。

## 日期评审

2026-12-30：按用户对后续方案的预授权选择 A，按 V1 至 V3 交接开发。未作独立人工评审。
