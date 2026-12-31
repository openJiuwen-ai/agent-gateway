---
id: B_20261230_1242_agentos-iam-transport-close
title: AgentOS 扩展正常关停遗留 IAM 长连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos/agentos_router]
files:
  - agent_gateway/extensions/agentos/agentos_router/agentos_authenticator.py
  - tests/unit_tests/gateway/test_adx_gateway_identity.py
  - tests/integration/gateway/test_link_tls_clients.py
designs: [D-20261230-1236-agentos-iam-transport-close]
---

# AgentOS 扩展正常关停遗留 IAM 长连接

2026-12-30，本机复现。启用 IAM 后，通过 `register_extensions` 装配客户端，在本机 HTTP/1.1
长连接服务上各完成一次校验、刷新，再调用两次扩展 `shutdown`。两侧均使用测试凭证和模拟响应。
基线五次都已关闭 ADX 控制面，IAM 客户端却仍打开，对端在 300 ms 内均未读到 EOF。

## 根因与修复

`ManagedAgentClient.shutdown` 只在认证器提供 `aclose` 时调用它。内置认证器缺少该方法，
原双向 TLS 测试直接关闭认证器的私有 HTTP 客户端，绕过了这个缺口。
补上关闭方法后还需在每次新尝试前检查连接状态，否则退避结束可能再次调用已经关闭的客户端。
不能通过移除校验器来表示关闭：是否配置 IAM 是身份策略，不是 HTTP 资源状态。

## 回归

旧实现中首次连接前和普通断开后两条装配用例均发现 IAM 未关闭，退避和双向 TLS 用例因缺少
`aclose` 失败。候选四例均通过；关停后带声明身份的校验仍失败，刷新和退避后重试均无新请求。
本机对照五次均观察到两个客户端关闭及 IAM 对端 EOF，只有原有校验与刷新两次请求。
见[资源边界](../../specs/southbound/S_02_adx-managed-client.md)和[环境与限制](../../features/F_20261230_1242_agentos-iam-transport-close.md)。
