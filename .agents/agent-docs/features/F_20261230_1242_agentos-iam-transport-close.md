---
id: F_20261230_1242_agentos-iam-transport-close
title: AgentOS 认证器随托管客户端释放 IAM 连接
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos/agentos_router]
files:
  - agent_gateway/extensions/agentos/agentos_router/agentos_authenticator.py
  - tests/unit_tests/gateway/test_adx_gateway_identity.py
  - tests/integration/gateway/test_link_tls_clients.py
designs: [D-20261230-1236-agentos-iam-transport-close]
---

# AgentOS 认证器随托管客户端释放 IAM 连接

2026-12-30，Refs #121。按 `D-20261230-1236-agentos-iam-transport-close` 方案 A 实施，无设计偏差。
补充[ADX 托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)，不替代既有身份校验和控制面清理决策。
见[故障记录](../bugfix/agentos/B_20261230_1242_agentos-iam-transport-close.md)。

## 实施与取舍

`AgentOSAuthenticator` 自行创建并关闭校验、刷新共用的 HTTP 客户端。实现既有可选的 `aclose`，
无需托管层访问其内部字段或强制无资源的认证器修改接口。普通断开保留 IAM；最终关停保留认证器引用，
使已启用的鉴权不会转入未配置校验器的路径。关闭后校验沿用循环末尾的服务不可用结果，刷新返回空值。
每次校验尝试与非空刷新只多一次本地关闭状态读取，无新增任务、锁、网络请求或逐帧操作。

## 行为证据

Windows，Python 3.14.0，pytest 9.1.1。基线 `77a34a4bd` 与本项工作树使用同一环境。

- `tests/auth/` 的 `test_agentos_authenticator.py`、`test_iam_token_authenticator.py`，
  `tests/unit_tests/extensions/` 的 `test_agentos_handshake_identity.py`、`test_adx_router.py`，
  `tests/unit_tests/gateway/test_adx_gateway_identity.py`、`tests/unit_tests/channel/test_web_proxy_refresh_lock_{release,reclaim}.py`
  及 `tests/integration/gateway/test_link_tls_clients.py`：基线 165 通过，候选 168 通过。
  两侧相同的三个工作区符号链接用例在创建链接时因 `WinError 1314` 失败，未验证这些路径。
- 本机双向 TLS 用例走公开关闭方法；HTTP 长连接对照见故障记录。含测试的反向依赖守卫无新增命中。

未执行全仓、外部 IAM 或真实 ADX 集群联调。未覆盖关停任务本身被取消，也不撤回已发出的请求。
调整认证器装配、HTTP 库、重试入口或关停顺序时重验两种装配时序、拒绝新请求及对端断开。
