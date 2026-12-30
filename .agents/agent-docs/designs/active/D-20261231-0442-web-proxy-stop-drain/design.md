---
id: D-20261231-0442-web-proxy-stop-drain
title: Web 代理端口与会话的取消收尾设计方案
slug: web-proxy-stop-drain
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-31
updated: 2026-12-31
approved-date: 2026-12-31
domain: channel
modules: [channel_manager]
scope: WebPortManager 摘除监听后的资源释放，不更改代理协议和底层超时
type: D
files: []
---

# Web 代理端口与会话的取消收尾设计方案

## 场景、约束与目标

注册表撤销端口时，`reconcile` 已从表中移除监听，后续 `close_all` 找不到它。
旧实现只保护第一次取消；再次取消可中断等待，旧端口还无法复用。
重配或停机时，`close_all` 即使等完监听也可能因取消跳过 HTTP 和 WebSocket 客户端会话。
应由摘除资源的管理器负责等到释放尝试结束，不要求调用方猜测是否要补跑。

`RegistryWatcherService` 驱动端口变化；`WebProxyMount` 在配置族锁内先停 watcher 再关管理器，
`WebChannel.stop` 仍负责进程退出兜底。保留这两种装配顺序。监听器的停止时限由 transport 管理，
会话由 WebChannel 按需构造。无配置、持久化或公开接口迁移，无待决选择。

## 方案与取舍

方案 A：在同一管理器内串行提交端口变更，按批并行停止被摘除的监听。
等待方被取消不取消已提交的关闭工作；收齐本批结果后再继续清理，最后传播取消或首个错误。
管理器锁在这段时间内延后其他写操作；端口查询和请求转发不取此锁。
监听停止和会话关闭均不回调管理器写入口。若以后引入此类回调，须先重新评估锁序。

把关闭任务丢给后台会让重配抢占旧地址；单独加 `finally` 也无法防止第二次取消或相邻监听提前返回。
不从协议层导入装配层的 `_shutdown`：这里需要并行等待监听，而非逐端口累加超时。

```mermaid
sequenceDiagram
    participant C as watcher 或停机方
    participant M as 端口管理器
    participant L as 已摘除监听
    participant S as 渠道会话
    C->>M: reconcile 或 close_all
    M->>M: 锁内摘除并拒绝新请求，停机时取消重试任务
    M->>L: 并行 stop
    C-->>M: 可多次取消等待
    L-->>M: 收齐本批结果
    opt close_all
        M->>S: 尝试关闭本挂载的两种会话
        S-->>M: 收齐结果
    end
    M-->>C: 释放锁，传递取消、错误或正常完成
```

## 接口与失败边界

- `async WebPortManager.reconcile(self, desired: dict[str, int]) -> None`：撤销只处理旧端口；
  正常完成再按现有 `_bind` 二次检查补绑。取消或失败不继续本次补绑，不触及共享会话。
- `async WebPortManager.close_all(self) -> None`：清空目标、失败及绑定表，收回重试任务，
  再等监听和会话。并发关闭不能越过已提交的释放；同一已关闭会话不重复关闭，
  退出时只清除仍指向原对象的字段。旧管理器不接管替换管理器的会话。
- 等锁前尚未摘除资源，仍允许被取消。进入释放后，调用方取消优先于普通错误；
  主动停止重试任务产生的预期取消不向外冒泡。某个关闭失败不等于对应资源已释放，
  不改变底层时限，不为不返回的第三方关闭函数新增完成保证。

## 影响、验证与交接

只修改 `web_proxy_listen.py` 的管理器清理及其单测，补充
[动态端口规约](../../../specs/agentos/S_03_web_tls_listeners.md)。不涉及监听地址、证书、路由与转发热路径。

| 场景 | 操作与通过条件 |
| --- | --- |
| V1 撤销 | 用事件阻塞两个监听，连续取消；均完成后才传播取消，无补绑，保留会话 |
| V2 停机 | 在重试、监听和会话阶段分别取消；所有关闭均被等待且只执行一次，保留调用方取消 |
| V3 异常与竞争 | 一个关闭失败、另一项未结束或并发关闭；不提前完成，后续资源仍被处理，错误可见，不误清替换对象 |
| V4 真实入口 | 本机启动两个动态端口与真实客户端会话；无取消、单次、两次取消后检查立即重绑和会话状态；复跑装配、代理及历史失败节点 |

2026-12-31：按用户对后续方案 A 的持续授权进入设计和开发。未记录额外人工评审；
本次不替代原有 TLS 或代理挂载决策，实际证据由开发记录维护。
