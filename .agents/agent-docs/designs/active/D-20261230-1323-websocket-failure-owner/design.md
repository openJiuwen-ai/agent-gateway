---
id: D-20261230-1323-websocket-failure-owner
title: 南向 WebSocket 收发故障按代次处理设计方案
slug: websocket-failure-owner
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: protocol
modules: [southbound/data]
scope: 已建立连接上的收发任务、故障通知与重连后的请求隔离
type: D
files: []
---

# 南向 WebSocket 收发故障按代次处理设计方案

## 背景、目标与范围

同一条连接断开，接收和写入可以先后报错。第一次异常让固定目标允许按需重连。
此时第二个异常仍能把刚恢复的连接设为未就绪，向新请求的队列写入旧故障。
托管客户端还会收到重复的断连通知，可能再触发一次池清理和预重连。
目标是一次故障只处理一次，保留原请求的异常、已有重连策略和正常断开行为。

## 前提与取舍

`WebSocketConnection` 在同一事件循环内工作。既有 `_connection_generation` 在显式断开
和致命错误时推进，写锁前后已用它拒绝过期请求。接收循环只在每次读取前取当前值，
不能约束尚未开始运行或从异常退避中恢复的旧任务。没有需要另行选择的外部依赖。

- D-01（方案 A）：把创建接收任务时的代次和请求开始写入时已校验的代次传到故障入口。
  只有仍持有当前代次的报告者可以撤销连接。复用队列锁，不增加任务和网络等待。
- 方案 B：等旧收发双方都退出再重连。慢写或迟迟不返回的接收会拖住恢复，且写入方可能正等对端关闭。
  只在托管池对通知去重也不能保护固定目标的响应队列。

## 详细设计

```mermaid
sequenceDiagram
    participant W as 旧写入
    participant C as 连接
    participant R as 旧接收
    participant N as 新请求
    W->>C: 代次 g 写入失败
    C->>C: 核对 g，推进代次，通知等待者与断连处理器
    N->>C: 按需重连并登记新队列
    R->>C: 代次 g 的关闭异常
    C-->>R: 代次不符，结束旧接收
    C-->>N: 仅投递新连接的响应
```

顺序反过来时，旧写入仍向原调用者抛出带原始原因的 `RuntimeError`，不重放请求。
显式断开先发生时，迟到异常不再触发通知。新连接自身的下一次故障照常处理。

1. `async _message_receiver_loop(self, generation: int) -> None` 在任务创建时绑定代次。
   每次取帧前和返回后都校验；包括退避后的下一轮。过期时退出，不接管新套接字。
2. `async _send_wire_payload(self, payload: dict[str, Any], generation: int) -> None`
   沿用写锁内核对过的请求代次。发送失败时传下去，不从错误返回时的连接重新取值。
3. `async _stop_receiver_after_fatal_error(self, exc: BaseException, generation: int) -> None`
   在队列锁内核对代次、推进代次、撤销就绪与连接引用并唤醒等待者，中间不让出事件循环。
   仅成功撤销的一方在锁外派发通知。回调仍按[原所有权规则](../../../features/F_20261225_1252_websocket-disconnect-callback-ownership.md)收尾。

## 影响、兼容与限制

只改 `southbound/data/websocket.py` 和直接使用私有方法的测试，补充代理回归、
[连接规约](../../../specs/southbound/S_04_websocket-connection.md)和中英文 E2A 参考。
不改对外接口、线格式、配置、握手、超时、弃单窗口和托管池策略，可整体回退。
检查成本为每次读取的常数次比较，不扫描额外队列。不会抢占阻塞的底层 I/O，
不保证并发显式建连，也不撤销已经派发的异步回调或已经写出的请求。

## 验证与交接

| 场景 | 控制点与通过条件 |
| --- | --- |
| V1 接收先失败 | 挂起写入，接收报告关闭后重连，再释放旧写入。原请求失败，通知一次，新请求成功且无额外握手。 |
| V2 写入先失败 | 等旧接收进入读取，写失败后在新连接挂起业务响应，再让旧接收报错。新响应正常送达，之后新故障可再次通知。 |
| V3 显式断开 | 正常断开并重新连接后再让旧写入报错。零故障通知，原错误不变，新连接可用。 |
| V4 正常路径 | 跑固定和托管连接、单次和流式、追踪及本机网络回归；检查无新增反向依赖。 |

2026-12-30：按用户对后续方案的持续授权选择 A，交由开发验证 V1 至 V4。
该授权不代表独立评审或验收完成。实际结果记录在实施和故障记录。
