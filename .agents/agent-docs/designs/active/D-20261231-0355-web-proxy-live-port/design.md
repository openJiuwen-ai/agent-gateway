---
id: D-20261231-0355-web-proxy-live-port
title: 第三方 Web 端口查询只读当前挂载
slug: web-proxy-live-port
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
tags: [web-proxy]
scope: 3rdagent.web 预热前后的监听状态与响应
related: []
type: D
files: []
---

# 第三方 Web 端口查询只读当前挂载

## 1. 背景与范围

`application/web.py` 注册的 `3rdagent.web` 应查询注册表驱动的监听器。现有入口在管理器缺失或关闭时
另起没有 watcher 的管理器。它还会跨沙箱预热保留端口号，此时原端口可能已转给另一类型。
仅修改该控制方法及测试装配，不改变 HTTP/WS 转发、注册表写入、鉴权、TLS 或沙箱分配。

## 2. 约束与决策

`WebProxyMount._start` 每次挂载都创建管理器并接线 watcher，卸载先复位开关。
`WebPortManager.reconcile` 先移除过期绑定，再等待关闭和重绑。查询和监听更新在同一事件循环执行。
预热以用户、类型和协议为参数，不依赖北向端口。无待决问题。

- 方案 A：保留管理器引用，发布端口前按类型重新读取该挂载的监听表。允许同挂载内成功换端口；
  管理器已替换则让客户端重查，避免旧会话与新挂载配置组合。管理器身份不再区分挂载时需重新设计。
- 方案 B：跨预热持有管理器锁。会延迟注册变更和停机，也不能阻止通道换挂载，故不采用。

## 3. 查询与收尾

```mermaid
sequenceDiagram
    participant Q as 3rdagent.web
    participant M as 已挂载的 WebPortManager
    participant R as 沙箱解析器
    participant W as 注册监听服务
    Q->>M: 检查注册和监听
    Q->>R: 按用户和类型预热
    W->>M: 等待期间可撤销、转移或重绑
    R-->>Q: 端点与释放回调，或创建中
    Q->>M: 核对通道仍指向该管理器，重读当前类型
    Q->>Q: 构造一次响应并调用 send_response
    Q->>R: finally 释放已取得的租约
```

`web_proxy_listen.handle_3rdagent_web` 保留原参数、开关、用户、类型及令牌校验顺序。
移除 `_manager_for`。查询不创建或启动管理器，首次无有效监听不预热。
正常和创建中结果均在发出含端口的响应前按下表复核；没有解析器时只需首次检查。

| 条件（按优先级） | 返回 |
| --- | --- |
| 代理禁用 | `WEB_PROXY_DISABLED` |
| 管理器缺失、关闭、替换或该类型已撤销 | `NO_WEB_ENDPOINT`，无端口或 URL |
| 已注册但尚未绑定 | `PORT_NOT_LISTENING`，仅提示该类型当前期望端口 |
| 当前监听有效 | 成功 URL 或 `AGENT_CREATING` 使用当前绑定端口，保留原重试秒数 |

解析器返回空值或普通异常仍按原错误返回。成功获得的代次释放回调在复核失败、发送失败或取消时
也只调用一次，不拦截取消。复核到发起发送之间不让出事件循环；不保证网络送达或浏览器访问时端口不再变动。

## 4. 实施与验收

先在 `test_web_proxy_channel.py` 显式装配管理器，再改控制方法。复用已有响应字段和错误码，
无配置、存储或客户端迁移，单次回滚即可撤销。沿用 `S_03_web_tls_listeners` 的地址与协议规则。

| 场景 | 操作与通过条件 |
| --- | --- |
| V1 | 缺失或关闭后查询，管理器引用不变，不启动保活任务、不调用解析器。 |
| V2 | 从注册入口预热期间调用真实 reconcile；撤销、转移、换端口、绑定失败和无关类型更新按表响应，含重试路径。 |
| V3 | 禁用、关闭或同端口换挂载均不发布旧 URL；成功取得的回调在拒绝、异常或取消后恰好释放一次。 |
| V4 | 回归通道与装配测试，使用真实本地监听器在预热等待点转移端口，确认新类型持有端口且旧查询被拒绝。 |

## 5. 确认与交接

2026-12-31：按用户对后续方案的明确默认同意授权采用 A，交 `jw-dev` 实施 V1 至 V4。
无独立评审人。实施证据由 features 维护。
