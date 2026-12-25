---
id: S_02_user_plane_expert_http
title: 企业版用户面专家包 HTTP 路径规约
type: S
author: whds5279
author_email: 2755136018@qq.com
modules: [enterprise, common, channel_manager/web]
files:
  - agent_gateway/common/expert_http_routes.py
  - agent_gateway/enterprise/capabilities/experts/http_routes.py
  - agent_gateway/enterprise/capabilities/experts/upload_guard.py
  - agent_gateway/enterprise/http_route_guard.py
  - agent_gateway/enterprise/plane.py
  - agent_gateway/channel_manager/web/web_http_routes.py
  - agent_gateway/southbound/data/rest_map.py
---

# 企业版用户面专家包 HTTP 路径规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_02 / user_plane_expert_http |
| 关联模块 | `agent_gateway/common`（路径表）；`agent_gateway/enterprise`（企业挂载与唯一性）；`agent_gateway/channel_manager/web`（用户面北向） |
| 最近一次修订日期 | 2026-12-24 |
| 关联 feature | [F_20261224_2158_user-plane-expert-http](../../features/F_20261224_2158_user-plane-expert-http.md) |

本规约定义企业版 Gateway 统一 HTTP 面上，用户面专家包专用网址与管理面模板同步网址如何共存。个人版不挂这些 HTTP 路由。

## 1. 范围与适用条件

- 路径表真源是 `agent_gateway.common.expert_http_routes.EXPERT_TEMPLATE_HTTP_ROUTES`。北向、南向和 AgentServer 挂载都读这张表。
- 管理面 `POST/PATCH/DELETE /api/v1/agent-templates` 是配置同步契约，本规约不改这些路径。
- 仅企业版挂载用户面专家 HTTP 路由。个人版 `mapped_routes_for_edition(enterprise=False)` 不含 `/agent-templates*`。

## 2. 用户面路径

| 方法 | 动词 | 路径 |
| --- | --- | --- |
| `agent_templates.create` | POST | `/agent-templates/actions/create` |
| `agent_templates.update` | PUT | `/agent-templates/{id}` |
| `agent_templates.delete` | POST | `/agent-templates/{id}/actions/delete` |
| `agent_templates.install` | POST | `/agent-templates/{id}/actions/install` |
| `agent_templates.uninstall` | POST | `/agent-templates/{id}/actions/uninstall` |
| `assets.stage_url` | POST | `/assets/actions/stage-url` |
| `assets.import` | POST | `/assets/import` |

北向实际挂载前缀为 `/api/v1`。`create`、`delete`、`install`、`uninstall`、`assets.stage_url`、`assets.import` 均接受 JSON 请求体。

## 3. 专家包上传窄门禁与错误码契约

企业版下，HTTP 与 WebSocket 入口在转发 `assets.stage_url` 和 `assets.import` 到 AgentServer 前，统一经过 `upload_guard.enterprise_expert_upload_denial(...)`：

1. **非企业版**：直接放行。
2. **`kind` 白名单（仅 `assets.import`）**：缺失或为空返回 `ASSET_KIND_REQUIRED`（400）；按公共层 `common/expert_packages.canonical_kind` 规范化（只认 `agent_template(s)` / `agent_group(s)`，区分大小写，不认连字符），不命中返回 `ASSET_KIND_NOT_ALLOWED`（403），不查管理面；命中时把 `params["kind"]` 改写为单数规范值再转发。
3. **模板开关与 Fail-Closed**：凭据与用户面门禁同源（HTTP 取 `platform_credential`：`Authorization` 头优先，否则 cookie `openjiuwen_user_access_token`）；校验凭据（`Bearer ...`）、`cluster_id`、`agent_template_id` 齐全，向管理面查询上下文布尔字段 `allow_local_expert_upload`；缺失凭据或查询异常一律拒绝。
4. **HTTP 状态码映射（`web_http_routes.py`）**：
   - `400`：`ASSET_INVALID_PACKAGE`、`ASSET_UNSAFE_PATH`、`ASSET_CREDENTIAL_DETECTED`、`ASSET_KIND_REQUIRED`
   - `401`：`ASSET_UPLOAD_UNAUTHORIZED`
   - `403`：`ASSET_EXPORT_FORBIDDEN`、`ASSET_BUILTIN_READ_ONLY`、`ASSET_UPLOAD_DISABLED`、`ASSET_UPLOAD_FORBIDDEN`、`ASSET_KIND_NOT_ALLOWED`
   - `404`：`ASSET_NOT_FOUND`
   - `409`：`ASSET_ALREADY_EXISTS`
   - `413`：`ASSET_LIMIT_EXCEEDED`
   - `503`：`ASSET_UPLOAD_POLICY_UNAVAILABLE`

## 4. 不变量

1. 企业版统一 FastAPI 应用上，`(HTTP 方法, 规范化路径)` 必须唯一。路径参数名不参与比较，`{id}` 与 `{template_id}` 视为同一段。
2. 展开路由时必须进入 `_IncludedRouter.original_router`，并补上 `include_context.prefix`。只扫 `app.routes` 顶层会漏掉管理面路由。
3. 用户面创建、删除路径不得与管理面 `POST /api/v1/agent-templates`、`DELETE /api/v1/agent-templates/{template_id}` 重合。
4. 链路 mTLS 按是否完整匹配管理面路由判定角色。新的用户面创建、删除路径判为 `web-server`。
5. 企业平面在挂完用户面路由后执行唯一性检查；发现重复则抛错，不回退个人版。
6. 新增用户面 HTTP 路径前，须先与管理面已注册的 `(方法, 路径)` 比较；同名资源的写接口优先使用 `/actions/<动作>` 子路径。

## 5. 验证

- `tests/unit_tests/gateway/test_expert_http_routes_contract.py`
- `tests/unit_tests/gateway/test_web_http_edition_mount.py`
- `tests/unit_tests/gateway/test_enterprise_expert_http_plane_conflict.py`
- `tests/unit_tests/gateway/test_enterprise_link_mtls.py`
- `tests/unit_tests/gateway/test_expert_upload_guard.py`
