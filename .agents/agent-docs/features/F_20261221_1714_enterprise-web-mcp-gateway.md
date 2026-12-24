---
id: F_20261221_1714_enterprise-web-mcp-gateway
title: 企业版 Web /mcp 命令门禁、目录与路由（批次二）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/http_routes/mapped.py
  - agent_gateway/channel_manager/web/invoke.py
  - agent_gateway/channel_manager/web/slash_command_guard.py
  - agent_gateway/channel_manager/web/web_http_routes.py
  - agent_gateway/message_handler/command_parser/slash_command.py
  - docs/README_EN.md
  - docs/en/reference/web-slash-commands.md
  - docs/zh/reference/gateway-web-api.md
  - tests/_support/contract_baselines/http_openapi.json
  - tests/unit_tests/gateway/test_command_routes.py
  - tests/unit_tests/gateway/test_mcp_plumbing.py
  - tests/unit_tests/gateway/test_slash_command.py
  - tests/unit_tests/gateway/test_slash_command_guard.py
designs: []
design_note: 无独立 D：按需求实施。
---

# 企业版 Web /mcp 命令门禁、目录与路由（批次二）

## 改动内容

- `message_handler/command_parser/slash_command.py`：`BUILTIN_COMMANDS_META` 在 compact 之后登记 `mcp`（zh「查看当前会话可用的 MCP 服务和工具」、en「View MCP services and tools available in the current session」，usage `/mcp [list|show <name>]`，example `/mcp show jira`，kind=built-in、takesArgs=True、scope=agent、execution=rpc、req_method=command.mcp、requires_session=True、available_modes=None）。可勾选参数不进 meta，由门禁的 `WEB_COMMAND_ARGS` 维护。
- `channel_manager/web/slash_command_guard.py`：`_GUARDED_METHOD_COMMANDS` 登记 `command.mcp → mcp`；`WEB_COMMAND_ARGS` 增加 `mcp: ("list", "show")`，命令目录过滤据此自动返回 mcp 的 `allowed_args`。`enterprise_slash_command_denial` 新增可选关键字 `params`（向后兼容）：mcp 按 action 逐个判断，缺省按 list，`list_tools` 跟随 show 勾选，action 先 strip/lower 归一化；mcp 未勾选、action 未勾选或配置读不到一律返回 `MCP_FORBIDDEN_ACTION`，写操作（add/update/enable/disable/remove/delete/inspect_inventory 等）不在可勾选清单、必然被拒。compact 分支保持原判定（`FORBIDDEN`）；个人版仍直接放行、不读配置。
- `channel_manager/web/invoke.py`：`dispatch_web_request` 调用门禁时传入 `params=params`，HTTP 与 WS 共用同一判定点。
- `channel_manager/web/http_routes/mapped.py`：`_COMMAND_ROUTES` 在 compact.status 之后新增 `POST /sessions/{session_id}/commands/mcp → command.mcp`（tags=commands，path_to_param 取 session_id，accept_body=True，bind_session_param=True），随 `WORKSPACE_ROUTES` 进入 `MAPPED_ROUTES`、catalog 与双版本挂载。
- `channel_manager/web/web_http_routes.py`：`_envelope_from_res` 错误码映射补 `MCP_BAD_REQUEST→400`、`MCP_FORBIDDEN_ACTION→403`、`MCP_NOT_FOUND→404`、`MCP_INTERNAL→500`、`MCP_CONFIG_UNAVAILABLE→503`。
- 既有登记核实后未改动：协议枚举已含 `ReqMethod.COMMAND_MCP`，`command.mcp` 已在 Web 转发集合 `_FORWARD_REQ_METHODS` 与 `_FORWARD_NO_LOCAL_HANDLER_METHODS`、南向 `rest_map` 已有 POST `/sessions/{session_id}/commands/mcp` 行；TUI 转发集合不加门禁相关改动。
- 测试与基线：`test_slash_command.py` 名单变为 fork/compact/mcp/plan/goal/persist/extension 并顺延下标、补 mcp 断言与中文描述；`test_slash_command_guard.py` 新增 mcp action 级勾选矩阵（list/show/list_tools、默认 action、写操作、失败关闭）与 dispatch 拒绝/转发用例，个人版用例覆盖 command.mcp；`test_command_routes.py` 扩为四条路由，补 mcp 绑定、params（路径 session_id 进 params、body action/name 透传）与目录过滤 allowed_args 用例；新增 `test_mcp_plumbing.py` 钉住协议枚举、Web 转发集合、REST 组装 POST 与 MCP 错误码映射；重新生成 `tests/_support/contract_baselines/http_openapi.json`（仅新增 mcp 路由）。
- 评审修复（2026-12-23，代码）：`enterprise_slash_command_denial` 的 mcp 分支改为要求 `required` 同时属于 Web 可勾选清单 `WEB_COMMAND_ARGS["mcp"]` 与模板勾选 `checked` 且模板含 `mcp` 配置，异常模板里列出 `add`/`update`/`remove` 等白名单外参数时也一律返回 `MCP_FORBIDDEN_ACTION`；`filter_commands_for_enterprise` 按参数授权的命令（`mcp`，`WEB_COMMAND_ARGS[name]` 非空）若模板勾选参数与 Web 入口参数交集为空则从目录省略（`compact` 这类命令级授权 `entry_args` 为空仍保留且 `allowed_args=[]`），目录可见性与执行门禁一致。
- 评审修复（2026-12-23，身份加固）：`read_slash_command_config` 的 `bot_id` 回退实例行路径新增 `match_identity` 校验，经 `agent_gateway.config.enterprise.expressions.matches` 按实例行 `match_expr` 核对路由身份（与 Runtime `AgentAdmissionAuthorizer` 同规则，未提供身份按空身份核对，表达式非法/不匹配失败关闭）；`_read_config_from_metadata` 同时读取 `metadata.user_groups`，带认证组织列表时要求路由 `group_id` 属于其中；伪造 WS 握手 query `bot_id` 读到不匹配模板时目录为空且执行被拒。显式说明：`bot_id` 本身仍是客户端声明、按实例行授权规则收敛；无约束（`match_expr` 为空）的实例资源按既有准入语义视为不限制。
- 评审修复（2026-12-23，文档与测试）：`docs/zh/reference/gateway-web-api.md` §4.7 补 `command.mcp` 网关处理/企业版门禁/只读分支/错误码、§9.4 标题去掉「批次一」并补 mcp 路由与错误码映射、§10.4 与附录 F 补 mcp 目录/门禁说明；`docs/en/reference/web-slash-commands.md` 升级为批次一+二参考（mcp 端点、动作门禁、目录过滤、错误码映射、有界任务登记与取消终态），`docs/README_EN.md` 行描述同步。`test_slash_command_guard.py` 补模板异常列出写操作参数仍拒绝、mcp 交集为空目录省略、`bot_id` 回退 `match_expr`/组织归属核对及未提供身份失败关闭用例。
- 评审修复（2026-12-24，安全与文档）：`read_slash_command_config` 移除 `agent_template_id` 入参，`_read_config_from_metadata` 只按 `routing.bot_id` → 实例行 `ref_template_id` 解析模板并执行 `match_expr`/组织归属校验；`agent_identity.agent_template_id` 仅作下游展示透传、不再参与网关授权；补充伪造 `agent_template_id` + 正常 `bot_id` 时执行门禁与目录均拒绝的回归。同步修正中英文文档：明确区分企业版 web 网关门禁 `MCP_FORBIDDEN_ACTION`/HTTP 403 与下游 `MCP_BAD_REQUEST`（仅限已通过门禁的受支持只读 action 参数校验失败）。

## 验证

- 2026-12-23（评审修复）：定向运行 `pytest tests/unit_tests/gateway/test_slash_command_guard.py tests/unit_tests/gateway/test_command_routes.py -q --no-cov`，102 passed；`git diff --check` 通过。
- 2026-12-24（安全与文档修复）：定向运行 `pytest tests/unit_tests/gateway/test_slash_command_guard.py tests/unit_tests/gateway/test_command_routes.py -q --no-cov`，101 passed；补跑 `test_mcp_plumbing.py`、`test_slash_command.py`、`test_compact_status_plumbing.py`，90 passed；`git diff --check` 通过。
