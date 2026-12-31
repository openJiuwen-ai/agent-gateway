---
id: D-20261230-1236-agentos-iam-transport-close
title: AgentOS 认证器接入托管客户端关停
slug: agentos-iam-transport-close
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: extensions
modules: [extensions/agentos/agentos_router]
scope: 关闭内置 IAM 认证器持有的 HTTP 连接并拒绝关闭后的新尝试
type: D
files: []
---

# AgentOS 认证器接入托管客户端关停

## 目标与职责

`AgentOSRouter` 仅在启用 IAM 时装配 `AgentOSAuthenticator`，交给 `AdxRouterClient`。
校验和刷新共享由认证器创建的 `httpx.AsyncClient`。`ManagedAgentClient.shutdown` 已在断开的
`finally` 中查找认证器的 `aclose`，但内置认证器缺少此方法，正常关停不能释放这份连接池。

采用 A：由持有连接的认证器实现可选关闭方法，沿用现有装配、调用顺序和异常传播。
不选 B（在托管客户端直接读取认证器私有 HTTP 字段），避免通用编排依赖内置实现；
也不要求所有 `CredentialAuthenticator` 实现持有资源。

## 详细设计

```mermaid
flowchart LR
    E[AgentOSRouter.shutdown] --> A[AdxRouterClient.shutdown]
    A --> M[ManagedAgentClient.shutdown]
    M --> D[断开托管连接]
    D -->|finally| V[AgentOSAuthenticator.aclose]
    V --> H[关闭共享 HTTP 客户端]
```

- `AgentOSAuthenticator.aclose(self) -> None` 为异步方法，等待自有 HTTP 客户端的 `aclose`。
  普通 `disconnect` 不结束认证器生命周期。扩展在首次连接前关闭也走同一清理路径。
- `authenticate` 保持凭证类型及空值校验。每次实际验证尝试前检查 HTTP 客户端的 `is_closed`，
  包括退避恢复后的重试。已关闭则以原有 `IAM_UNAVAILABLE` 失败，不接受声明身份，不重建连接。
  `refresh_access_token` 在关闭后返回 `None`。不清空认证器引用，避免触发未开启 IAM 的回退逻辑。
- 状态来自已有连接池，不增加独立开关、锁或任务。正常调用每次尝试增加一次本地状态读取，
  既有 TLS、请求内容、身份解释、重试次数和时限不变。同步 `S_02_adx-managed-client` 的资源边界。

## 验收与限制

| 场景 | 检查入口与条件 |
| --- | --- |
| V1 真实装配 | 启用 IAM，通过扩展注册取得客户端，关闭前能验证和刷新；首次连接前或连接后关停，认证与 ADX 控制连接都应关闭，重复关停无额外请求 |
| V2 拒绝新尝试 | 关闭后非空凭证校验失败，刷新无结果；在重试等待中关闭也不再次请求。无关闭方法的替身仍能正常退出 |
| V3 连接释放 | 本机长连接对端应在扩展关停后观察到断开；本机双向 TLS 用例通过认证器关闭接口释放客户端 |

限单事件循环内正常完成的关停；不保证撤回已经发出的请求、立刻唤醒退避睡眠或处理关停自身被中断。
不改身份策略、配置、线协议或其他客户端。无迁移或待决事项。

## 日期评审

2026-12-30：按用户对后续方案的明确预授权选择 A，以 V1 至 V3 交接开发。未作独立人工评审。
