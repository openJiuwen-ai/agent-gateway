---
id: F_20261223_0031_native-business-hooks
title: 业务边界入口共用原生 identity_verify 与准入回退
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2, agent_gateway/channel_manager/web, agent_gateway/channel_manager/protocol/a2a, agent_gateway/channel_manager/im_platforms]
files:
  - agent_gateway/extensions_v2/native_hooks.py
  - agent_gateway/channel_manager/web/web_http_dispatch.py
  - agent_gateway/channel_manager/web/web_channel_app.py
  - agent_gateway/channel_manager/protocol/a2a/security.py
  - agent_gateway/channel_manager/im_platforms/inbound_dispatch.py
  - tests/unit_tests/gateway/extensions_v2/test_native_hooks.py
designs: []
design_note: 逐字重复的原生钩子收敛为共享工厂，钩子契约、错误码与各入口的缓存/快照语义逐项不变、无公开契约变化，按 jw-coding-flow 评估无需独立设计。
---

# 业务边界入口共用原生 identity_verify 与准入回退

2026-12-23，Refs #121。`gateway.identity_resolve` 与 `gateway.admission_decide` 在 4 个协议入口被触发：
Web HTTP（`web_http_dispatch`）、Web WS（`web_channel_app`）、A2A ingress（`protocol/a2a/security`）、IM 入站
（`im_platforms/inbound_dispatch`）。每个入口都要给扩展链递两个原生钩子，代码逐字重复：

- `identity_verify` 服务 3 份（HTTP / WS / A2A）：先比对 provider、再拒绝 `credential_ref`、再取主体，
  `Rejected` 原样透传、非 `ResolvedPrincipal` 回 `UNAUTHENTICATED`、否则组装 `VerifiedEvidence`；
- 带守卫的准入回退 4 份（HTTP / WS / A2A / IM）：intent 或 attributes 变了就回
  `NOT_SUPPORTED`（文案带入口标签），否则 `Admitted()`。

同一份契约抄了 7 处，任何一处调整（错误码、文案、比较口径）都要同步 4 个文件。

现在新增只依赖 `business_models` 的模块 `agent_gateway/extensions_v2/native_hooks.py`：
`make_identity_verify(*, provider, resolve)` 与 `make_native_admission(*, intent, attributes, label)`。
各入口保留自己的主体查找（`_verified_principal`）与 attributes 取值方式，7 处调用点各收敛为一次工厂调用。
生产代码 +131/−66（`git diff --numstat` 口径），测试 +271（17 个新用例）。

## 保留的差异（显式未统一）

| 位置 | 规则 | 说明 |
| --- | --- | --- |
| `web_http_dispatch` / `a2a/security` | `admission_attributes = dict(admission_input.attributes)` 快照传入工厂 | 原生门禁已按该输入跑过，之后再改原对象也算变更；保持更严的比较 |
| `web_channel_app` / `inbound_dispatch` | 直接传 `admission_input.attributes`（活映射） | 与基线一致：两边同时变化时仍然相等 |
| HTTP / A2A 的主体缓存 | `_verified_principal` 里 `verified` / `verified_identity` 只解析一次 | 工厂不缓存，缓存归入口 |
| WS 的主体查找 | `native_principal` 为空时才调 `native_identity`；握手被拒时 `native_principal` 仍为空 | 差分里 `ws/denied` 两次 `identity_verify` 触发 2 次 `authenticate_handshake`，与基线一致 |
| `web_proxy_connect.py:651`、`protocol/ssh/server.py:293` | `async def native_admission(_value)` 直接 `return Admitted()` | 不做输入守卫，契约不同，保留原样 |

## 决策

- **工厂放新的叶子模块，只 import `business_models`**：`business_models` 是纯数据模块，不应长出行为；
  `business_runtime` 挂着扩展运行时/装配链，`web_channel_app` 又是函数内延迟导入。叶子模块让钩子契约可以单独导入，
  也让单测可以只对契约做断言。
- **`resolve` 由调用方提供**：三个入口的主体来源不同（HTTP 走 `native_identity` + 缓存、WS 先看 `native_principal`、
  A2A 走 `resolve_identity` + 缓存），工厂只负责"拿到主体之后"的统一判定，缓存语义留在入口。
- **工厂内部不缓存**：WS 握手被拒时主体不会被记入 `native_principal`，第二次 `identity_verify` 会重新解析；
  若把缓存收进工厂，这条可观察行为会变（差分 `ws/denied` 的 `authenticate_handshake` 计数会从 2 变 1）。
- **`label` 作为参数**：错误文案 `native {label} admission does not support input changes` 逐字保留，
  HTTP / WS / A2A / IM 四个标签不变。
- **attributes 由调用点决定传快照还是活映射**：工厂按值比较，不复制、不冻结，调用点原有语义一字不改。

## 拒绝的方案

- **把工厂放进 `business_models` / `business_runtime`**：前者是纯数据模块；后者会把手写钩子契约绑到运行时模块的导入链上。
- **统一 `web_proxy` / `ssh` 的无守卫回退**：它们忽略输入直接放行，与"只允许重放同一输入"的守卫契约不同，强行统一会改行为。
- **工厂自己复制/冻结 attributes**：会改变 WS / IM 的活映射语义（差分敏感度自检里 5 个 dispatch 场景会翻转）。
- **顺手把 `native_identity` / `resolve_identity` 也抽成工厂**：三者的主体来源、拒绝文案与缓存都不同，本轮只统一真正同构的部分。

## 验证

- **差分对照**（`diff_native_hooks.py`，不进仓）：基线 worktree（`bf6309cd7`）与候选各起一个进程，
  patch 掉 `invoke_business` 捕获生产真正递给扩展链的 `identity_verify` 与准入回退，再直接驱动这些闭包。
  16 个场景（dispatch 5 / ws 4 / a2a 5 / im 2）0 处不一致。记录内容：入口返回值、业务事件序列、钩子结果
  （`Rejected` 码与文案 / `VerifiedEvidence` 字段 / `Admitted`）、解析计数器（`decide_user_plane_http`、
  `unified_gate`、`authenticate_handshake`、`hash_credential`）、审计调用、ASGI 发送消息、回调与日志记录。
  身份探针覆盖：异 provider、`credential_ref`、本 provider 连调两次（第二次暴露入口自身缓存）；
  准入探针覆盖：原对象、等值副本、改 intent、改 attributes、原地改 `admission_input.attributes`
  （快照入口回 `NOT_SUPPORTED`，活映射入口仍 `Admitted`）。
- **差分脚本敏感度自检**（不进仓）：干净候选 0 差异；去掉工厂里的 `credential_ref` 守卫 → 14 处差异；
  把 dispatch 的快照改成活映射 → 5 处差异（全部落在 dispatch 的 `admission` 键）。
- **新增单测** `tests/unit_tests/gateway/extensions_v2/test_native_hooks.py` 17 项：身份契约 6 项
  （异 provider、`credential_ref`、`Rejected` 透传、匿名主体、`VerifiedEvidence` 字段、工厂不缓存）、
  准入契约 5 项（等值输入放行、改 intent / 改 attributes 拒绝含标签文案、快照与活映射对比）、
  结构守卫 4 项（3 处 `make_identity_verify` + 4 处 `make_native_admission` 且无内联定义、标签与 attributes 取值形态、
  两处无守卫回退仍内联、模块只 import `__future__`/`collections.abc`/`typing`/`business_models`）。
- **定向运行**：新用例 + 业务身份/准入相关 22 个测试文件共 755 passed / 3 skipped。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9918 通过 / 46 失败 / 38 跳过 / 7 错误（10009 项）；
  基线与前几轮同为 `bf6309cd7`，9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）。多出的 17 项即新增用例，全部通过；
  junit 逐项比对 candidate-only 0、baseline-only 0。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录
  （`web_method_register/workspace.py`），本轮未新增。
- **导出面核对**：`extensions_v2/__init__.py` 的 `_LAZY_EXPORTS` / `__all__` 未变，`native_hooks` 是新的包内私有子模块；
  4 个入口模块删除的导入（`Admitted` / `IdentityVerifyInput` / `VerifiedEvidence`）在各自文件内已无其它引用，
  `a2a/security.py` 仍保留 `Admitted`（`isinstance(admission, Admitted)`）。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未运行 integration 与 `st_test`。

## 遗留

- `web_proxy_connect.py:651` 与 `protocol/ssh/server.py:293` 的无守卫回退未统一（见上表）。
- `extensions_v2` 业务边界没有模块级 AGENTS.md 与集中 spec，本轮以真实代码、差分与行为测试为依据。
- `identity_verify` 的 provider 校验仍以"本次调用起始的 provider"为准（由调用点传入），未在工厂内做其它来源校验。
