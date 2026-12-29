---
id: F_20261224_2158_user-plane-expert-http
title: 企业版用户面专家包路由与上传门禁
type: F
author: whds5279
author_email: 2755136018@qq.com
modules: [enterprise, common, channel_manager/web]
files:
  - agent_gateway/common/expert_http_routes.py
  - agent_gateway/common/expert_packages.py
  - agent_gateway/common/http_paths.py
  - agent_gateway/common/protocol_methods.py
  - agent_gateway/enterprise/capabilities/experts/http_routes.py
  - agent_gateway/enterprise/capabilities/experts/upload_guard.py
  - agent_gateway/enterprise/capabilities/skill_upload/policy.py
  - agent_gateway/enterprise/config/manager_config/core/template/expert_package_template.py
  - agent_gateway/enterprise/http_route_guard.py
  - agent_gateway/enterprise/plane.py
  - agent_gateway/channel_manager/web/invoke.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/channel_manager/web/web_http_dispatch.py
  - agent_gateway/channel_manager/web/web_http_routes.py
  - agent_gateway/channel_manager/web/http_routes/mapped.py
  - agent_gateway/southbound/data/rest_map.py
  - tests/unit_tests/gateway/test_expert_http_routes_contract.py
  - tests/unit_tests/gateway/test_enterprise_expert_http_plane_conflict.py
  - tests/unit_tests/gateway/test_expert_upload_guard.py
  - tests/unit_tests/gateway/test_web_http_edition_mount.py
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
  - tests/unit_tests/gateway/test_package_allowlist_catalog.py
  - tests/unit_tests/extensions/test_southbound_route_contract.py
designs: []
design_note: 无独立 D：在既有统一 HTTP 面与专家包白名单契约上新增企业版用户面专家包写接口和上传门禁，不改管理面同步契约；当前契约见 S_02_user_plane_expert_http。
---

# 企业版用户面专家包路由与上传门禁实施与决策归档

## 关联依据

- 设计：无独立设计。
- spec：[S_02_user_plane_expert_http](../specs/enterprise/S_02_user_plane_expert_http.md)（新增，用户面专家包路径、上传门禁、`ASSET_*` 状态码与路由唯一性不变量）。
- 日期：2026-12-24。
- 实际实施范围：企业版北向新增专家包 `create` / `update` / `delete` 与 `assets.stage_url`；移除 `agent_groups.import_local` HTTP 路由；企业平面挂载后校验路由唯一；`assets.stage_url` / `assets.import` 上传门禁；`ASSET_*` 错误码到 HTTP 状态码映射；移除 `HIDDEN_HUB_ASSET_IDS`。个人版不挂这些 HTTP 路由。

## 决策归属与关系

新决定。AgentServer 侧的 `kind` 一致性校验与 `assets.stage_url` 实现见 jiuwenswarm `F_20261224_2158_enterprise-expert-self-create`；管理面 `upload_local_expert` 开关见 agent-runtime 专家包设计。

## 上下文与跨边界影响

企业版 Gateway 把管理面配置同步路由（调用方为管理面 `manager_server`）和用户面业务路由（调用方为浏览器，经用户面后端把 `/gateway-api` 改写为 `/api`）挂在同一个 FastAPI 应用、同一个 `/api/v1` 前缀下。管理面先注册，Starlette 取第一个完整匹配。管理面已占用 `POST /api/v1/agent-templates` 与 `DELETE /api/v1/agent-templates/{template_id}`，用户面同方法同路径的请求会进入管理面处理器。

上传门禁的开关来源：管理面 Agent 上下文字段 `allow_local_expert_upload`（由模板 `upload_local_expert` 映射），Gateway 用用户凭据按 `cluster_id` + `agent_template_id` 查询。

## 实际实现与开发决策

1. **用户面专家包写接口使用 `/actions/` 子路径**（`common/expert_http_routes.py`、`enterprise/capabilities/experts/http_routes.py`）：`create` 为 `POST /agent-templates/actions/create`，`delete` 为 `POST /agent-templates/{id}/actions/delete`，`update` 为 `PUT /agent-templates/{id}`（管理面用 `PATCH`，不冲突）。路径表 `EXPERT_TEMPLATE_HTTP_ROUTES` 是北向、南向共用的唯一真源。
2. **企业平面路由唯一性守卫**（`enterprise/http_route_guard.py`、`enterprise/plane.py`）：企业平面挂完用户面路由后，递归展开 `_IncludedRouter.original_router` 并补上 `include_context.prefix`，按"方法 + 规范化路径"（路径参数名不参与比较，规范化与 mapped 路由表自检共用 `common/http_paths.normalize_route_path`）断言唯一；重复则抛 `EnterprisePlaneError`，启动失败，不回退。只扫 `app.routes` 顶层会漏掉以 include 方式挂载的管理面路由。
3. **移除 `agent_groups.import_local` HTTP 路由**：企业版浏览器无法提供 AgentServer 可读的本地路径，企业版改走 OBS 暂存加 `assets.import`。
4. **上传门禁**（`enterprise/capabilities/experts/upload_guard.py`，只在 `invoke.dispatch_web_request` 调用一次，HTTP 与 WS 共用该入口）：
   - 仅企业版、仅 `assets.stage_url` 与 `assets.import`。
   - 企业版前端只走 HTTP，不在 `web_connect.py` 的扩展拦截前再内联一次：检视意见（!1303）指出 WS 放行路径会串行查两次管理面，已删除内联调用。
   - 凭据取 `platform_credential`（`Authorization` 头优先，否则 cookie `openjiuwen_user_access_token`），与用户面门禁认证的凭据一致；此前 HTTP 只读请求头，只带 cookie 的调用方会被判为缺凭据（503）。
   - `assets.import` 先校验 `kind`：缺失报 `ASSET_KIND_REQUIRED`；用公共层 `canonical_kind` 规范化，不命中报 `ASSET_KIND_NOT_ALLOWED`，命中则把规范值写回 `params["kind"]`；这一步不查管理面。检视意见（!1303）后删除门禁自建的别名表：连字符、大小写变体不再放行，避免与公共层口径分叉；前端只发规范值，不受影响。
   - 再查 `allow_local_expert_upload`，失败关闭：凭据或上下文缺失、查询异常报 `ASSET_UPLOAD_POLICY_UNAVAILABLE`；管理面拒绝凭据或无权访问该上下文分别报 `ASSET_UPLOAD_UNAUTHORIZED` / `ASSET_UPLOAD_FORBIDDEN`；开关未开报 `ASSET_UPLOAD_DISABLED`。
   - 只看 `allow_local_expert_upload`，不看 `allow_local_skill_upload`：专家包携带的 skill 不出现在「我的技能」，技能上传开关对它没有业务含义。
   - 上下文查询复用技能上传策略的实现，抽出 `skill_upload/policy.py::query_agent_context_flag(field=...)`，`query_allow_local_skill_upload` 行为不变。
5. **`ASSET_*` 错误码到 HTTP 状态码映射**（`web_http_routes.py`）：400/401/403/404/409/413/503，未登记的码仍回落 500。
6. **`assets.stage_url` 路由**（`mapped.py`、`southbound/data/rest_map.py`、`protocol_methods.py`）：`POST /assets/actions/stage-url`。
7. **移除 `HIDDEN_HUB_ASSET_IDS`**（`common/expert_packages.py`、`manager_config/.../expert_package_template.py`）：不再在写入专家包模板时拒绝原隐藏的 Hub 资产；非法资产 ID 仍拒绝。可见范围由管理员在专家包模板中选择决定。

### 拒绝的方案

- **用户面资源整体改名为 `/expert-templates`**：已对外的列表、详情、安装接口需要新旧双路由过渡，且只解决一个资源名，管理面其余十余类模板仍可能冲突。
- **调整注册顺序让用户面先注册**：只是反转截获方向，管理面下发会被用户面截获，后果更重。
- **仅靠链路 mTLS 区分**：mTLS 处于 `off` / `observe` 时没有角色校验，且不能解决同名路由的匹配问题。
- **在 AgentServer 侧查询上传开关**：AgentServer 不持有用户面凭据与管理面查询通道；Gateway 已有技能上传策略查询，复用成本最低，并能同时覆盖 HTTP 与 WebSocket 入口。

## 与设计的偏差

无独立设计，不适用。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-24 / 路由契约、企业平面冲突、上传门禁、版本挂载、专家包目录、南向路由契约 | 本地分支已 rebase 至 `origin/develop`；Windows，`agent-gateway/.venv` | `./.venv/Scripts/python.exe -m pytest tests/unit_tests/gateway/test_expert_http_routes_contract.py tests/unit_tests/gateway/test_web_http_edition_mount.py tests/unit_tests/gateway/test_enterprise_expert_http_plane_conflict.py tests/unit_tests/gateway/test_expert_upload_guard.py tests/unit_tests/gateway/test_package_allowlist_catalog.py tests/unit_tests/extensions/test_southbound_route_contract.py -q --no-cov` | 55 通过 | 无 |
| 2026-12-25 / !1303 检视修复：路径规范化公共化、`kind` 复用 `canonical_kind` 并回写 | 基于 `096ec1cc5` 的本地改动；Windows，`agent-gateway/.venv` | `./.venv/Scripts/python.exe -m pytest tests/unit_tests/gateway/test_expert_upload_guard.py tests/unit_tests/gateway/test_enterprise_expert_http_plane_conflict.py tests/unit_tests/gateway/test_command_routes.py tests/unit_tests/test_web_http.py tests/unit_tests/gateway/test_expert_http_routes_contract.py tests/unit_tests/gateway/test_web_http_edition_mount.py -q --no-cov` | 230 通过 | 无 |
| 2026-12-25 / !1303 检视修复：HTTP 上传凭据改用 `platform_credential`、删除 WS 内联专家门禁 | 同上 | 上一行 6 个文件加 `test_skill_upload_gate.py`；另跑引用 `_handle_request_message` / `_handle_raw_message` 的 21 个测试文件 | 271 通过；681 通过、4 跳过 | 无 |
| — / `test_enterprise_link_mtls.py` | — | 同上 | 未执行 | 该文件含启动真实监听的用例，需在部署节点运行 |
| — / 部署联调 | — | 企业版部署后表单创建、编辑、删除专家；上传专家/专家团 zip，开关开启与关闭两种情况 | 未执行 | 需在部署节点验证 |

冲突回归用例使用真实 `build_web_channel_app()` 组装企业版应用：用户面创建、删除到达用户面处理器，管理面创建处理器只在管理面路径上被调用。

## 验证结论

- 已证明范围：用户面专家包路径不与管理面冲突、企业平面路由唯一性守卫、上传门禁的 `kind` 校验与失败关闭、`ASSET_*` 状态码映射、隐藏资产移除，均有单元测试支撑。
- 未覆盖或未通过的承诺：mTLS 角色判定的真实监听用例与部署联调未执行。
- 可支持的交付判断：单元测试层面满足；合入前需在部署节点补 mTLS 用例与端到端验证。

### 覆盖与资料同步

已同步：新增 S_02；更新 `docs/zh/reference/gateway-web-api.md` 的专家包写接口路径与企业版资产上传说明。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 管理面同步接口与用户面业务接口共用 `/api/v1` 命名空间 | 范围外，结构性问题 | 新增用户面路径须与管理面已注册路由比较，由唯一性守卫兜底；链路 mTLS 为 `off` / `observe` 时，用户面入口可到达管理面同步接口（依据代码推断，未实测） | 单独立项：管理面同步接口改用独立前缀，再演进到独立端口 |
| WS 上传门禁凭据回退读 cookie `openjiuwen_access_token`（`web_connect.py::_ws_authorization`），前端实际只写 `openjiuwen_user_access_token` | 存量（skill 上传审批引入），与本特性无关；企业版前端不走 WS | 企业版若显式改用 WS，skill / 专家包上传门禁拿不到凭据、回 503 | 另提单：`_ws_authorization` 先取 `platform_credential`，保留旧 cookie 兼容 |
| WS 上 `skills.import_upload` / `skills.upload.finalize` 门禁在扩展拦截前后各执行一次 | 存量；finalize 第二次会在扩展改写后重新套用审批单字段，有防护作用 | 企业版走 WS 时管理面请求翻倍 | 另提单：缓存审批结果后再去重 |
