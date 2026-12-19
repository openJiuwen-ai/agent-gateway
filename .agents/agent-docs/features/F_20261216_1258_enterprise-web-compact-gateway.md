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
  - agent_gateway/channel_manager/web/web_http_routes.py
  - agent_gateway/common/protocol_methods.py
  - agent_gateway/southbound/data/rest_map.py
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
- `invoke.dispatch_web_request`：门禁插在转发前，HTTP 与 WS 共用同一判定点；`commands.list` 加入 `_LOCAL_ROUTING_IDENTITY_METHODS`。
- `common/protocol_methods.py`、`southbound/data/rest_map.py`：登记 `command.compact.status`（GET `/sessions/{session_id}/commands/compact/{operation_id}`），与 Agent 侧请求方法对齐。
- `http_routes/mapped.py`：新增命令路由 `GET /api/v1/commands`、`POST /api/v1/sessions/{session_id}/commands/compact`、`GET /api/v1/sessions/{session_id}/commands/compact/{operation_id}`（挂入 `WORKSPACE_ROUTES`，tags=commands；状态路由路径参数取 `session_id` 与 `operation_id`）。
- `app_web_handlers.py`：`commands.list` handler 企业版调用 `filter_commands_for_enterprise`；`command.compact.status` 加入 Web 转发集合（TUI 转发集合保持不含）。
- `web_http_routes.py`：`AGENT_SERVER_TIMEOUT` 北向映射为 504。
- 测试与基线：`test_slash_command_guard.py`、`test_command_routes.py`、`test_compact_status_plumbing.py`（覆盖协议枚举登记、Web 转发集合、TUI 转发集合不含状态查询、REST 组装与 compact 错误码映射），更新 `tests/_support/contract_baselines/http_openapi.json` 契约基线（补充状态查询路由）。
