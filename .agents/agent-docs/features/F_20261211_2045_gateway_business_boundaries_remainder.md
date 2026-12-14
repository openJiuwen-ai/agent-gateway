---
id: F_20261211_2045_gateway_business_boundaries_remainder
title: Gateway 业务边界事件补齐（normalize 之外 12 个事件）
type: F
author: GuoRen868
author_email: 1269192170@qq.com
modules: [agent_gateway/extensions_v2, agent_gateway/application, agent_gateway/message_handler, agent_gateway/routing, agent_gateway/channel_manager, agent_gateway/southbound/orchestration]
files: [agent_gateway/extensions_v2/business_models.py, agent_gateway/extensions_v2/business_runtime.py, agent_gateway/extensions_v2/business_streams.py, agent_gateway/extensions_v2/handler_ops/gateway_ops.py, agent_gateway/extensions_v2/runtime.py, agent_gateway/extensions_v2/__init__.py, agent_gateway/extensions_v2/assembly.py, agent_gateway/application/inbound.py, agent_gateway/message_handler/message_handler.py, agent_gateway/routing/protocol_runtime.py, agent_gateway/channel_manager/web/web_http_dispatch.py, agent_gateway/channel_manager/web/web_channel_app.py, agent_gateway/channel_manager/web/enterprise_files.py, agent_gateway/channel_manager/protocol/acp/acp_connect.py, agent_gateway/channel_manager/protocol/ag_ui/http.py, agent_gateway/channel_manager/protocol/a2a/a2a_connect.py, agent_gateway/southbound/orchestration/client.py, agent_gateway/southbound/orchestration/static/router.py, agent_gateway/southbound/orchestration/static/client.py, agent_gateway/southbound/orchestration/delegated/router.py, agent_gateway/southbound/orchestration/managed/router.py]
designs: []
design_note: 承接 `F_20261211_1715_gateway_message_normalize_event`，从同一 13 事件边界候选中补齐 normalize 之外的 12 个事件；未单独建立设计文档，契约以 business_models.py / business_runtime.py 为准。
---

# Gateway 业务边界事件补齐（normalize 之外 12 个事件）实施与决策归档

## 关联依据

- 设计：无独立设计文档；`gateway.message_normalize` 已由 #876 单独交付，本次补齐其余 12 个事件。
- spec：暂无对应模块 spec，事件契约以 `agent_gateway/extensions_v2/business_models.py` 与 `business_runtime.py` 为唯一来源。
- 日期：2026-12-11。
- 实际实施范围：`identity_resolve`、`admission_decide`、`session_bind_decide`、`authorization_decide`、`method_route`、`southbound_target`、`southbound_dispatch`、`southbound_cancel`、`southbound_file`、`southbound_control`、`event_project`、`delivery_decide` 共 12 个事件的契约、core-handler 封装、真实入口与行为测试。

## 上下文与跨边界影响

- 候选实现基于旧 develop（落后 218 提交），本次移植到最新 develop（southbound 已拆为 `static/router.py`、`static/client.py`、`delegated/router.py`、`managed/router.py`）；`RouteRequest/RoutePolicy` 随包重组迁移，事件契约不变。
- 所有入口在无插件时走 native 单次执行；有插件时经 `ExtensionEventBus` 触发，handler 可接管或经 ops 改写，拒绝/接管后不保留旧副作用。
- `invoke_business` 仅隔离 context 并与可信快照比较，payload 字段与调用方共享，使授权后篡改资源可被 core 侧检出并以 `FORBIDDEN` 拒绝。
- `event_project` / `delivery_decide` 只做结果投影与投递决策；独立 Ops 不递归触发事件（`_NOTIFY_ACTIVE` 守卫）。

## 实际实现与开发决策

- 框架：`business_models.py` 补全 `BOUNDARIES`、输入/结果模型与资源查询模型；`business_runtime.py` 的 `execute_operation`/`execute_service` 支持 operations/services、`replace` 后重新校验输入、`guard next` 与失败重抛；`business_streams.py` 统一 `result_stream/wrap_stream`。
- 导入边界：`extensions_v2/__init__.py` 与 `assembly.py` 改为惰性导出/导入，保证 cold import 不拖入 runtime/openjiuwen。
- Web/HTTP：`web_http_dispatch.py` 接入 identity/admission/session_bind/method_route，保留 Origin 校验与 keycloak 发布，原生身份对象单独保存；`enterprise_files.py` 接入 session_bind 与 southbound file 事件。
- 协议入口：ACP、AG-UI、A2A、SSH、TUI、Web Proxy、IM inbound 均以真实请求构造事件输入并消费 typed 结果；AG-UI direct 应答标记 `local` 以避免回放校验误判。
- 南向：`static/router.py` 负责 target 解析；`static/client.py` 负责 dispatch/cancel/file/control 的 native 执行；`delegated/router.py` 与 `managed/router.py` 复用同一组边界并在本地执行前后保持原有 router 语义。
- 消息主循环：`message_handler.py` 保留 normalize 行为，仅补充 session_bind/method_route/authorization 边界；入站 pipeline 失败沿用基线降级转发。
- 测试适配：仅因包路径重组、`MessagePreprocessor` 构造简化、normalize 后参数补齐而调整既有用例；新增候选边界用例均保留，`test_resource_queries.py` 按用户要求保留。

## 与设计的偏差

- 候选的 readiness observation 共享（`_consume_running_observation`）保留：registration 与 websocket 消费者共享同一代 sandbox 的一次 running 轮询，避免重复 GET 与跨代复用；develop 原用例的 `waits == 2` 相应调整为 `waits == 1`，并保留 candidate 的三条共享/代际测试。
- 未纳入候选中的无关重构；`southbound` 仅按最新 develop 的包结构重写路径。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-14 南向事件套件 | 工作树 `_gateway_events_20261211`，基线 `bcca72ed1`（#876 合入后 develop） | `pytest tests/unit_tests/gateway/test_business_southbound_cancel.py tests/unit_tests/gateway/test_business_southbound_dispatch.py tests/unit_tests/gateway/test_business_southbound_target.py tests/unit_tests/gateway/test_business_managed_files.py tests/unit_tests/gateway/test_business_managed_targets.py tests/unit_tests/gateway/test_delegated_authorization_boundary.py tests/unit_tests/gateway/test_delegated_target_boundary.py -q --no-cov` | 239 passed | 无 |
| 2026-12-14 其余边界套件 | 同上 | `pytest tests/unit_tests/gateway/extensions_v2/test_business_runtime.py tests/unit_tests/gateway/extensions_v2/test_business_streams.py tests/unit_tests/gateway/extensions_v2/test_resource_queries.py tests/unit_tests/gateway/test_protocol_runtime_business_boundaries.py tests/unit_tests/gateway/test_protocol_runtime_import_contract.py tests/unit_tests/channel/test_a2a_ingress_boundaries.py tests/unit_tests/channel/test_acp_business_boundaries.py tests/unit_tests/channel/test_web_ws_business_identity.py tests/unit_tests/gateway/test_web_http_business_identity.py tests/unit_tests/gateway/test_web_http_session_bind_boundary.py tests/unit_tests/gateway/test_im_session_binding_boundary.py tests/unit_tests/gateway/test_web_business_output.py -q --no-cov` | 335 passed | 无 |
| 2026-12-14 入口与既有用例回归 | 同上 | `pytest tests/unit_tests/gateway/test_inbound_business_method_route.py tests/unit_tests/gateway/test_business_authorization.py tests/unit_tests/gateway/test_enterprise_files.py tests/unit_tests/gateway/test_agent_preparation_trace.py tests/unit_tests/gateway/extensions_v2/test_gateway_auth_points.py tests/unit_tests/gateway/extensions_v2/test_gateway_message_normalize.py tests/unit_tests/gateway/test_application_assembly_contract.py -q --no-cov` | 223 passed | 无 |
| 2026-12-14 自定义 target 集成 | 同上 | `pytest tests/integration/gateway/test_business_custom_target_ws.py -q --no-cov` | 5 passed | 无 |
| 2026-12-14 定向合并批次 | 同上 | 上述套件 + `test_message_handler_evolution.py`、`test_ag_ui.py`、`test_app_web_handlers.py`、`test_web_http_edition_mount.py`、`test_slack_channel.py`、`test_ssh_channel.py`、`test_web_proxy_channel.py`、`test_workspace_web_handlers.py`、`test_adx_streaming.py`、`test_agentos_router.py`、`test_runtime_unary_resend_and_retry_budget.py` 合并执行 | 1807 passed | 无 |
| 2026-12-14 gateway + channel 全量单测 | 同上 | `pytest tests/unit_tests/gateway tests/unit_tests/channel -q --no-cov`，日志 `_gateway_boundary_evidence/gateway_channel_full3_20261214.log` | `6868 passed, 20 skipped, 28 failed in 870.84s` | 28 项均为既有顺序/环境类：11 项 `channel/test_trajectory_http.py` + 1 项 `test_enterprise_user_plane_entries.py` 因进程内 origin 校验被开启而 403；2 项 dotenv 路径、6 项 mTLS 证书、1 项进程锁、1 项 CRLF、1 项 DingTalk 生命周期、1 项 cron 初始化、4 项 TUI 时序；单独或小批次复跑均通过 |

### 可见行为、副作用与证据有效范围

- identity/admission/session_bind：HTTP、WebSocket、A2A、ACP、SSH、TUI、IM 的真实入口均先构造身份/准入/绑定事件；拒绝时不建立会话、不派发消息。
- method_route/authorization：web 入站与 WS 协议入口均消费 typed route；授权后篡改资源被 core 检出并以 `FORBIDDEN` 拒绝，未投递。
- 南向：target 解析、dispatch、cancel、file、control 均有真实客户端/路由入口用例；取消/失败路径不残留旧 HTTP/WS 副作用。
- event_project/delivery_decide：AG-UI 与 IM 输出按 typed 投递决策执行；Ops 调用不递归触发事件。

## 验证结论

- 已证明范围：12 个事件契约、native 单次执行、真实入口消费 typed 结果、拒绝/接管无旧副作用、南向五类事件的真实执行路径。
- 未覆盖或未通过的承诺：全量套件中的顺序污染与环境类失败不属于本次改动，按既有基线归因处理。
- 可支持的交付判断：满足多事件补齐的交付条件；normalize 单事件已由 #876 交付，本次 stacked PR 关联 #353。

### 覆盖与资料同步

已盘点 `extensions_v2`、`application`、`message_handler`、`routing`、`channel_manager`、`southbound/orchestration` 六个模块的改动路径；未修改仓库级 AGENTS/spec。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 全量套件 trajectory/用户面路由用例 | 顺序污染：`test_app_gateway_acp.py` 导入 `agent_gateway.app_gateway` 时写入 `JIUWENSWARM_ENABLE_ORIGIN_CHECK=1`，导致后续无 Origin 的 trajectory 请求被 403；基线 `bcca72ed1` 同样复现，单独执行或仅执行本文件均通过 | 与本改动无关；已用基线对照确认 | 由对应模块维护者修复顺序隔离（测试内清理该环境变量） |
| DingTalk/dotenv/mTLS/CRLF/锁/cron 等环境类用例 | 基线复现的环境/依赖问题 | 不阻塞本次范围 | 由环境或对应模块维护者处理 |
| `test_tui_request_correlation.py` 4 项全量时序失败 | 全量负载下 `_session_bind_tasks` 计数竞态；单独执行、与 mtls/lifecycle/acp 批次复跑均通过；本次改动未修改 `session.switch` 路径 | 与本改动无关 | 由 TUI 模块补充确定性同步 |
