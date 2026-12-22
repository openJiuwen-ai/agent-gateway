---
id: B_20261222_1829_enterprise-project-remove-routing-identity
title: 企业版 project.remove 未携带连接路由身份，被网关路由拒绝
type: B
author: w00804416
author_email: wwhneu@126.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 单个 Web handler 补齐既有路由身份契约的传递，不改变 RPC、事件或错误码，无独立设计。
---

# 企业版 project.remove 路由身份缺失修复记录

## 现象与影响

2026-12-12，openJiuwen/jiuwenswarm #8381。企业版 Web 端删除项目失败：`project.remove`
只携带 `project_id`，返回 `ok=false`、`code=SERVICE_UNAVAILABLE`、
`error="Agent routing identity is required"`。项目仍然可见（`project.info` 返回
`hidden=false`），同名项目无法再次创建。

同一连接上 `project.create`、`session.create`、`chat.send` 均成功，只有
`project.remove` 失败。issue 附件 `gateway.log` 中两条告警均来自
`agent_gateway.routing.e2a_proxy.fetch_agent_unary`（`[project.remove] ... 转发失败 ...
error=Agent routing identity is required`）：失败发生在网关路由阶段，请求没有到达
AgentServer。个人版不受影响。

## 关联设计与当前契约

无独立设计，依据当前路由身份契约（模块说明见 `common/request_identity.py`）：

- Web 入口把可信身份保存在连接对象上：WS 握手写 `ws._web_routing`，HTTP 分发写
  `outbound._web_routing`。身份不写入业务 `params`。
- 南向请求通过 `apply_routing_metadata` 把身份写入信封 `channel_context`：
  `user_id` 在顶层，`group_id` / `bot_id` 在 `routing` 内。
- 企业版 `identity_from_envelope`（`southbound/orchestration/delegated/router.py`）
  只从 `channel_context` 读取三元组，不完整时抛出
  `FatalRouteError("Agent routing identity is required", code="FORBIDDEN")`。
- `proxy_unary_request` 会自动附加连接上的路由身份；`fetch_agent_unary` 把调用方传入的
  `metadata` 原样交给信封，不从连接推断身份。

## 根因与修复决策

`_project_remove` 需要在定时任务的串行提交内转发，因此没有走 `proxy_unary_request`，
而是直接调用 `fetch_agent_unary`，但没有传 `metadata`。信封的 `channel_context` 没有
路由身份，企业版路由在网关内部抛错；`fetch_agent_unary` 把异常统一包装为
`SERVICE_UNAVAILABLE`。提交失败后 `hide_project_jobs` 恢复已停用的定时任务并继续抛出，
AgentServer 侧的删除逻辑从未被触发。

修复：`commit()` 调用 `fetch_agent_unary` 时传入
`apply_routing_metadata(None, getattr(ws, "_web_routing", None))`，与 `proxy_unary_request`
及同文件 task ASR 的既有写法一致。连接上没有 `_web_routing` 时该表达式返回空字典，
`e2a_from_agent_fields` 不会写入 `metadata`，信封与修复前完全相同。

考虑过的备选：

- 放宽 `identity_from_envelope`，或从 `params` 读取身份：破坏“企业版身份只来自可信连接”
  的约束，拒绝。
- 把 `project.remove` 改回 `proxy_unary_request`：失去“先停用定时任务、失败即恢复”的
  提交语义，拒绝。
- 复用 `_cron_agent_routing_metadata`：该函数的语义限定在 cron 场景，直接调用
  `apply_routing_metadata` 更明确，未采用。

HTTP 入口 `DELETE /projects/{project_id}` 同样映射到 `project.remove`，并通过
`outbound._web_routing` 取得身份，本修复一并覆盖。

## 回归证据与适用范围

候选为分支 `wwh_1222`（基于 `cdfb737b0`）上的改动。验证环境是 wwh1 调试环境的
gateway 容器（镜像 `jiuwenswarm-gateway-ocp-amd64:0.1.0beta02`，Python 3.11.13，
`openjiuwen-e2a 0.3.1`）；pytest 9.2.0 与 pytest-asyncio 1.5.0 解压在容器 `/tmp` 下通过
`PYTHONPATH` 加载，没有修改 site-packages。入口为 `python -m pytest -o addopts=
-p no:cacheprovider --asyncio-mode=auto`。

新增用例位于 `tests/unit_tests/gateway/test_app_web_handlers.py`：

- `test_project_remove_carries_trusted_routing_identity`：企业版下调用真实的
  `identity_from_envelope` 校验 handler 发出的信封。修复前失败，修复后通过。
- `test_project_remove_without_web_routing_invents_no_identity`：连接没有路由身份时信封
  只保留顶层 `user_id`。修复前后均通过，用于守护个人版行为不变。

同时运行 `test_app_web_handlers.py` 与
`tests/unit_tests/extensions/test_runtime_identity_admission.py`：共 316 项，315 项通过。
失败的 `test_cron_live_uses_routed_metadata_for_normal_web_session_ids[metadata1-200-404]`
在未修改的基线 `a029c3abd` 上同样失败（`web_http_routes.py` 的 `_session_live` 读取
`request.headers`），与本次改动无关。

环境差异需要说明：该镜像内置的 e2a 0.3.1 中 `E2AEnvelope` 没有 `agent_id` 字段，不带
路由身份的信封会在 `identity_from_envelope` 中先抛出 `AttributeError`，而不是 issue
环境中的 `FatalRouteError`。两者都表示信封缺少路由身份，因此个人版用例只通过
`routing_triple_from_envelope` 断言。

未验证范围：真实企业版环境的端到端操作和 HTTP DELETE。重验条件：网关加载本修复后，
按 issue 步骤执行 `project.create`、`chat.send`、`project.remove`，应返回 `ok=true`，
且 `project.info(include_hidden=true)` 返回 `hidden=true`。

## 防错模式与资料同步

绕过 `proxy_unary_request`、直接调用 `fetch_agent_unary` 的 Web handler 必须显式传入
连接上的路由身份，否则企业版下请求会在网关内部被拒绝。本次没有新增 spec，仅新增本记录
并刷新索引。

## 遗留与后续

- 同文件的 `_hooks_list` 以及 `_path_set` 读取旧配置时，调用 `fetch_agent_unary` 同样没有
  传入 `metadata`，企业版下可能出现同类失败，需要单独核查。
- `test_cron_live_uses_routed_metadata_for_normal_web_session_ids[metadata1-200-404]`
  是既有失败，需要单独修复。
