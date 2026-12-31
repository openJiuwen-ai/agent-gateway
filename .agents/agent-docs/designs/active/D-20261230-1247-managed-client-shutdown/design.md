---
id: D-20261230-1247-managed-client-shutdown
title: 托管客户端持有断开与最终关停任务
slug: managed-client-shutdown
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: routing
modules: [southbound/orchestration/managed, extensions/adx, extensions/agentos/agentos_router]
scope: 等待者取消和重复调用时继续完成已开始的托管客户端清理
type: D
files: []
---

# 托管客户端持有断开与最终关停任务

## 场景与决策

应用先关扩展，再断开南向客户端。扩展和托管客户端都在开始清理时写入关闭标记；
连接池取走全部已缓存连接后逐个断开。若等待者在第一个连接处被取消，后续调用只看到关闭标记，
无法等到其余连接、控制面和注册表收尾。标记能决定准入，不能证明资源已经释放。

采用 A：客户端在同一事件循环内分别持有每轮断开和一次最终关停的任务。扩展只转交关停，
平台特有的最后清理放进受保护的任务。每轮最多增加两个清理任务，不在请求或分片路径加锁。
不选 B（仅保护单个连接的断开），它无法继续遍历已移出的连接或保护后续注册表清理。
也不让扩展单独管理关停任务，直接使用客户端的入口应得到同样的保证。

## 生命周期与实现边界

```mermaid
sequenceDiagram
    participant A as 断开调用方
    participant C as ManagedAgentClient
    participant D as 断开任务
    participant E as 扩展关停调用方
    participant S as 最终关停任务
    A->>C: disconnect()
    C->>D: 标记不可用并登记一次断开
    E->>C: shutdown()
    C->>S: 登记最终关停，复用断开任务
    A--xC: 取消自己的等待
    D-->>S: 后台任务、连接、控制面、注册表收尾
    S->>S: 可选认证器关闭和 ADX 最后清理
    S-->>E: 完成或抛出异常
```

1. `ManagedAgentClient.disconnect(self) -> None` 与 `shutdown(self) -> None` 均为异步方法。
   从可用状态开始断开时，在首次让出执行权前设置 `_closed` 和 `_server_ready`，登记独立任务。
   断开任务沿用原有停止顺序和注册表 `finally`，不加入自身要取消的后台集合。并发断开等待同一任务，
   已断开且无在途任务时保持空操作。断开只等待自己的阶段，不依赖可选认证器。
2. `shutdown` 取得或启动断开，另持有一个最终关停任务。断开完成或失败后，仍在 `finally`
   调用内部异步 `_close_resources(self) -> None`：基类关闭可选认证器，ADX 子类在外层
   `finally` 沿用控制端兜底关闭，覆盖从未连接的情况。`AgentOSRouter.shutdown` 无独立早退标记。
3. 外部调用通过 `asyncio.shield` 等待。被取消者立即收到取消；未取消者观察同一阶段的结果或异常。
   无等待者时也观察任务异常。已启动的清理任务不等待自己，不因重复关停重放最终清理。
4. `connect(self, uri: str) -> None` 在断开进行中或最终关停开始后拒绝激活，抛出 `RuntimeError`。
   控制端连接返回时也要核对期间是否启动过清理，不能重新发布就绪。普通断开完成后保留原连接入口，
   不为后端重建已经关闭的 HTTP 资源。同步 `S_02_adx-managed-client`。

## 通过条件与限制

| 场景 | 构造与观察 |
| --- | --- |
| V1 普通断开 | 缓存两个用户的连接，阻塞首个关闭，取消等待者；再次断开须等待，两连接、控制面及注册表依次收尾，未提前关闭认证器 |
| V2 最终关停 | 从扩展关停或与普通断开交错，取消首个等待者；重复关停等待同一轮，断开未结束不得提前释放最终资源；本机 WSS 双连接均断开 |
| V3 失败与重入 | 断开失败仍执行注册表、认证和 ADX 兜底；认证关闭被阻塞或失败时，其他等待者观察结果，首次连接前也适用；自身回调不互等 |
| V4 状态 | 排空期间拒绝连接，最终关停后不得重启；普通断开后用可复用的控制端替身验证下一轮能够独立停止 |

限已开始的清理与等待者取消。保留底层操作的超时及失败策略，不处理进程退出、直接取消内部任务、
任意回调间循环依赖、在途业务请求的撤销或建连任务的整体回收。无协议、持久化或部署迁移，无待决事项。

## 日期评审

2026-12-30：依据用户对后续方案及开发的预授权采用 A，按 V1 至 V4 交接开发。未作独立人工评审。
