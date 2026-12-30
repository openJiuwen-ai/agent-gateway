---
id: D-20261230-1155-southbound-pool-retirement
title: 南向连接池在等待者取消后继续释放连接的设计方案
type: D
slug: southbound-pool-retirement
stage: active
status: in-development
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: protocol
modules: [southbound/data]
files: []
tags: [websocket, cancellation, lifecycle]
scope: ConnectionPool 摘除连接后的清理责任与重新准入
---

# 南向连接池在等待者取消后继续释放连接的设计方案

## 1. 问题与范围

个人版恢复会断开固定目标后重连，应用停止会关闭整个传输。两条路径都先从 `ConnectionPool`
移除连接再等待释放。等待者此时取消会打断清理，下一次关闭却找不到原连接。
例如推送处理器正在退出时，连接已清空内部套接字引用，尚未真正关闭套接字。

本次只处理 `AgentDataTransport` 使用的目标连接池。固定目标传输复用同一 `WebSocketConnection`
对象，旧清理结束前不能将它交给下一次建连。保留[固定客户端的恢复顺序](../../../specs/southbound/S_03_static-client.md)
和[连接内部任务的归属](../../../specs/southbound/S_04_websocket-connection.md)。
不改路由、请求重试、传输协议、托管实例池或 Runtime 推送池。

## 2. 约束与选择

- D-01，方案 A：由池持有已开始的释放批次，取消只结束本次等待。后续操作仍按原有池锁顺序等待释放。
  这样恢复超时可以及时退出，也不会让旧清理晚于下一次建连。代价是取消后仍可能有一个批次在执行。
- 方案 B：取消时原地等清理完成再传播。释放阻塞会延迟恢复超时，重复取消又可能打断后续等待。
  单独屏蔽取消但不保留等待关系也不行，旧连接清理可能重置下一代的就绪状态。
- 假设同一池在同一事件循环内使用，底层释放不依赖重新取得同一池的准入锁。沿用原有锁粒度，
  不对清理新增超时。没有待决问题。

## 3. 详细设计

下图表示单次释放已受理后，原等待者与后续操作分别看到的结果。

```mermaid
sequenceDiagram
    participant R as 恢复或停机调用者
    participant P as 目标连接池
    participant T as 本批释放
    participant N as 后续调用者
    R->>P: disconnect(target) 或 close()
    P->>P: 等待前批结束，摘除目标或停止准入并清表
    P->>T: 取消在建连接并等待工厂退出，断开已建连接
    opt 调用者取消
        P-->>R: 传播取消，本批继续
    end
    N->>P: start / get / disconnect / close
    T-->>P: 所有释放结束
    P->>P: 释放批次引用
    P-->>N: 按当前运行状态处理
```

1. `async disconnect(target: ConnectionTarget) -> None` 与 `async close() -> None` 共用一处批次管理。
   在准入锁内决定范围并移除条目；等待锁或前批期间取消的操作未受理，不得在稍后移除新连接。
   `peek` 仍只看当前条目。`close` 同时停止准入，直到显式 `start`。
2. 沿用 `_dispose` 的在建与已建分工，工厂自行清理部分建连。批内并行等待全部结束，尚在等待的
   发起方按原条目顺序获得首个释放错误。若发起方已取消，池取回结果并仅按错误类型记录失败；
   后续操作等待完成，不重复抛出旧错误、不重试断开。
3. 不在请求、首帧或增量上创建释放任务。新的 `get` 与 `start` 也要遵守原批次的等待关系，
   已等待建连的请求仍检查条目身份，已撤销的建连仍映射为 `NOT_SENT`。

## 4. 实施影响与验收

只修改 `southbound/data/connection_pool.py` 的资源管理，补充连接池与固定客户端测试，
在固定客户端规约记录适用条件。接口、配置与已存数据无迁移要求。

| 场景 | 入口和通过条件 |
| --- | --- |
| V1 | 固定客户端收到推送后，在其退出期间取消断开。原等待者及时得到取消，再次断开须等推送完成，套接字关闭且就绪清除。 |
| V2 | 分别暂停单目标释放和全池关闭，取消等待者，验证后续获取或重启不能越过旧批次，排队操作取消无副作用。 |
| V3 | 在建连接进入工厂清理后取消外层，清理不再遭连带取消，原等待者得到未发送；多目标仍并行清理，首错与异常回收可观察。 |
| V4 | 复验正常连接复用、个人恢复、企业固定地址发送、推送、断线重连和本机 WebSocket 通信。 |

不保证底层永久阻塞、清理自身失败或事件循环强制退出时连接已释放。直接调用底层连接、
其他连接池、业务请求内部的按需重连均不在本次等待关系内。

## 5. 确认与交接

2026-12-30：依据用户对后续方案 A、设计及开发的持续授权，按 D-01、V1 至 V4 推进。
无独立人工评审。实际行为和验证证据交由实施及故障记录维护。
