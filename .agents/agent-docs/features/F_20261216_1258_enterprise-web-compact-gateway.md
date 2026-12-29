---
id: F_20261216_1258_enterprise-web-compact-gateway
title: 企业版 Web 斜杠命令门禁与目录过滤（批次一）
type: F
author: hanxinyang
author_email: xyhan226@163.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - agent_gateway/channel_manager/web/http_routes/mapped.py
  - agent_gateway/channel_manager/web/invoke.py
  - agent_gateway/channel_manager/web/slash_command_guard.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/channel_manager/web/web_http_routes.py
  - agent_gateway/common/protocol_methods.py
  - agent_gateway/enterprise/config/effective/loader.py
  - agent_gateway/southbound/data/rest_map.py
  - docs/README.md
  - docs/README_EN.md
  - docs/en/reference/web-slash-commands.md
  - docs/zh/reference/gateway-web-api.md
  - tests/_support/contract_baselines/http_openapi.json
  - tests/unit_tests/gateway/test_command_routes.py
  - tests/unit_tests/gateway/test_compact_status_plumbing.py
  - tests/unit_tests/gateway/test_slash_command_guard.py
designs: []
design_note: 无独立 D：按需求实施。
---

# 企业版 Web 斜杠命令门禁与目录过滤（批次一）

## 改动内容

- 新增 `channel_manager/web/slash_command_guard.py`：企业版按 Agent 模板的 `slash_commands` 配置控制 `command.compact` 与 `command.compact.status`（未勾选返回 `FORBIDDEN`）并过滤 `commands.list` 目录（只保留已勾选且有 Web 执行入口的命令，附 `allowed_args`）；配置缺失或读取失败按全部未勾选处理；个人版不过滤、不拦截。
- `invoke.dispatch_web_request`：门禁插在转发前，HTTP 与 WS 共用同一判定点；受信 `metadata` 经 `_MethodHandlerInvocation.metadata` 携带，由 `_invoke_method_handler` 按 handler 签名注入（与 `user_id` 同一机制）。
- `common/protocol_methods.py`、`southbound/data/rest_map.py`：登记 `command.compact.status`（GET `/sessions/{session_id}/commands/compact/{operation_id}`），与 Agent 侧请求方法对齐。
- `http_routes/mapped.py`：新增命令路由 `GET /api/v1/commands`、`POST /api/v1/sessions/{session_id}/commands/compact`、`GET /api/v1/sessions/{session_id}/commands/compact/{operation_id}`（挂入 `WORKSPACE_ROUTES`，tags=commands；状态路由路径参数取 `session_id` 与 `operation_id`）。
- `app_web_handlers.py`：`commands.list` handler 声明 `metadata` 参数，企业版调用 `filter_commands_for_enterprise(payload, metadata)`；`command.compact.status` 加入 Web 转发集合（TUI 转发集合保持不含）。
- 身份判定（评审修复）：执行门禁与目录过滤共用 `_read_config_from_metadata`，只读 metadata 中的路由身份（`routing.bot_id` → 实例行 `ref_template_id`；2026-12-24 评审后不再采信 `agent_identity.agent_template_id`），不读客户端 params 的 `agent_template_id`/`bot_id`——防止按注入模板过滤目录、绕过 `GATEWAY_WEB_HTTP_TRUST_CLIENT_HEADERS` 关闭开关；`commands.list` 相应移出 `_LOCAL_ROUTING_IDENTITY_METHODS`，params 不再承担身份传递。
- `enterprise/config/effective/loader.py`（评审修复）：行读取 `fetch_agent_template_row` / `fetch_instance_agent_resource` 转公共 API 并加入 `__all__`，门禁不再 import 私有方法。
- API 参考同步（评审修复）：中文 `docs/zh/reference/gateway-web-api.md` §4.7 补 compact 企业版门禁与异步分支、新增 `command.compact.status` 契约，§9.4 列三个 HTTP 端点与错误码映射，§10.4 `commands.list` 补企业版过滤/`allowed_args`/失败关闭，附录 A/F 与计数同步（+1 方法）；新增英文聚焦参考 `docs/en/reference/web-slash-commands.md`（完整 Web API 以中文为权威），两个 README 补索引。
- `web_http_routes.py`：`AGENT_SERVER_TIMEOUT` 北向映射为 504。
- 测试与基线：`test_slash_command_guard.py`、`test_command_routes.py`、`test_compact_status_plumbing.py`（覆盖协议枚举登记、Web 转发集合、TUI 转发集合不含状态查询、REST 组装与 compact 错误码映射），更新 `tests/_support/contract_baselines/http_openapi.json` 契约基线（补充状态查询路由）。
