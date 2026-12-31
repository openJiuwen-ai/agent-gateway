---
id: D-20261229-1759-revocation-store-lifecycle
title: AgentOS 吊销订阅快照客户端生命周期设计方案
type: D
slug: revocation-store-lifecycle
stage: active
status: in-development
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: [用户]
created: 2026-12-29
updated: 2026-12-29
approved-date: 2026-12-29
domain: extensions
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/assembly.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py
scope: 装配自建的 EtcdRevocationStore 及其快照 HTTP 客户端
related: [D-20261210-1341-agentos-auth-revocation]
---

# AgentOS 吊销订阅快照客户端生命周期设计方案

## 1. 问题、目标与范围

一体机启动时，`assemble_revocation` 创建存储。首次读取快照时，`EtcdJsonClient` 才创建
HTTP 客户端。每一轮退出时，`EtcdWatchStream.__aexit__` 释放的是 Watch 响应，并不关闭快照客户端。
`GatewayServices` 把正常关停和装配回滚都交给 `RevocationRuntime.stop()`，后者没有接管存储的关闭。
目标是在这一个入口完成释放，不让应用层了解 etcd，也不干预调用方共享的存储。

本设计补充 `D-20261210-1341-agentos-auth-revocation` 的装配决定，沿用
[订阅规约](../../../specs/agentos/S_02_auth_revocation_subscription.md) 4.2h 和 4.3 的部署条件、
就绪检查、暂停、Watch 和执行器清理规则。不改变删除记录、鉴权、传输选型、公共依赖或配置。

## 2. 约束与取舍

- **A，按创建路径划分所有权。** 只有工厂构造的运行时接管其专用存储。运行时与订阅在同一个事件循环上；
  订阅只用 `snapshot` 和 `open_watch`。直接传给 `RevocationRuntime` 的存储仍归调用方，即使它是同一具体类型。
- **B，全部注入即转移所有权。** 不采用。`RevocationStore` 没有关闭协议；要求它有 `aclose` 会破坏旧实现，
  仅探测同名方法则可能误关调用方借出的 KV 客户端。除非调用方明确移交资源，否则不按能力推断所有权。
- 不在每轮结束时关闭快照客户端。重连需要重读快照，连接池属于整个运行时。正常进程重启重新装配；
  终止后的运行时不用于重启，已关闭的清理执行器也不支持重新登记。没有待决方向。

## 3. 详细设计

```mermaid
sequenceDiagram
    participant A as 应用
    participant R as 吊销运行时
    participant S as 订阅
    participant K as 自建存储
    A->>R: start()
    loop 初次订阅或重连
        S->>K: 读快照，复用 HTTP 客户端
        S->>K: 建立新 Watch，按轮释放响应
    end
    A->>R: stop() 或启动失败回滚
    opt 工厂创建的存储
        R->>K: 标记终止，禁止新读取和开流
    end
    R->>S: 关闸并限时停止
    R->>R: 按原顺序收尾执行器
    opt 工厂创建的存储（即使前序收尾抛错）
        R->>K: 共用一次关闭任务
        K->>K: EtcdRevocationStore.aclose()
    end
```

1. `assembly.py` 的工厂在通过部署条件后创建私有 `_RuntimeStore`，将同一存储作为订阅读取端和
   运行时的专用资源。公共构造函数与 `RevocationStore` 协议保持不变。借用路径不登记关闭责任。
2. `_RuntimeStore.snapshot(prefix)` 和 `open_watch(prefix, *, start_revision)` 保持原参数和返回值。
   首次关闭开始即禁止新的读取和开流。`EtcdJsonClient.aclose()` 会清空缓存，之后读取会另建客户端；
   因此订阅主任务在停止超时后才恢复时，访问已终止的存储要以取消退出，不能触发重试或重新分配资源。
   已在运行的 Watch 仍由订阅管理，不承诺强制结束拒绝取消的协程。
3. `RevocationRuntime.stop() -> None` 在原有收尾的 `finally` 内等待自建存储释放。
   启动超时复用 `stop()`；自建路径在启动异常或取消时也回滚，并保留原始失败。
   从未启动的回滚不得创建 HTTP 客户端。暂停和自动重连均不调用运行时停止。
4. `_RuntimeStore.aclose() -> None` 在首次让出事件循环前登记唯一关闭任务；并发停止共享任务。
   用 `asyncio.wait` 限时等待，沿用 `SHUTDOWN_DRAIN_TIMEOUT_SECONDS` 作为独立关闭等待上限。
   超时告警，不取消底层关闭；取消等待者不取消关闭任务，调用方仍收到取消。关闭普通异常在任务内记录，
   不覆盖启动失败或原停机异常，不盲目重试。重复停止不重新分配资源。

## 4. 影响、验证与限制

仅在 `assembly.py` 实现，复用 `watch.py`、`common/etcd/client.py` 的现有关闭接口。同步 4.2h、
实施与故障记录。每次快照和开流只检查本地状态；请求转发、事件处理路径不增加等待。无数据迁移，可整体回退。

| 场景 | 入口与控制 | 通过条件 |
| --- | --- | --- |
| V1 正常与重连 | 工厂、真实 KV 读取、模拟 HTTP 和 Watch | 重连前后共用客户端；停止后客户端关闭，重复停止只关一次 |
| V2 失败与回滚 | 快照不可用、启动取消、未启动或执行器异常 | 无就绪误报；保留原异常；关闭已创建的资源，不为清理创建连接 |
| V3 外部资源 | 直接注入可关闭和不可关闭存储 | 不要求新接口，不关闭借入的存储或 KV 客户端 |
| V4 竞争与故障 | 用事件控制并发关闭、等待取消、超时、关闭抛错和迟到快照 | 最多一次关闭，超时有界，迟到读取不再建连接，关闭错误可观察 |
| V5 兼容 | 原有装配、订阅、Web 闸门和回环 Watch | 部署分支、清理顺序和读写行为不变 |

关闭超时或失败不等于资源已成功释放；事件循环退出后不能保证未完成任务继续执行。
模拟网络能检查客户端关闭和请求顺序，不能证明真实集群的套接字状态。

## 5. 评审与交接

2026-12-29，用户选择方案 A，明确同意形成详细设计后继续开发、测试、检视及正式 PR 交付。
按 V1 至 V5 验证，执行证据归入实施记录。
