---
id: F_20261205_1754_enterprise_user_plane_auth
title: 企业版用户面认证与准入收进 Gateway
type: F
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [enterprise, channel_manager/web, extensions/runtime_management_extension]
files: [agent_gateway/enterprise/user_plane_auth/__init__.py, agent_gateway/enterprise/user_plane_auth/enabled.py, agent_gateway/enterprise/user_plane_auth/user_plane_gate.py, agent_gateway/channel_manager/web/web_http_dispatch.py, agent_gateway/channel_manager/web/web_http_routes.py, agent_gateway/channel_manager/web/web_channel_app.py, agent_gateway/channel_manager/web/web_connect.py, agent_gateway/channel_manager/web/enterprise_files.py, agent_gateway/channel_manager/web/trajectory_http.py, agent_gateway/extensions/runtime_management_extension/agent_authorization.py]
designs: [D-20261205-1646-enterprise-user-plane-auth]
design_note: null
---

# 企业版用户面认证与准入收进 Gateway 实施与决策归档

## 关联依据

- 设计：[D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md)。
- spec：[S_01_user_plane_auth](../specs/enterprise/S_01_user_plane_auth.md)，适用于企业版 runtime 模式下的用户面入口。
- 日期：2026-12-05。
- 实际实施范围：`agent_gateway/enterprise/user_plane_auth/` 包（平台会话认证器、声明身份对账、实例准入、Manager 库数据来源、门禁、启用判定和配置），以及它在 HTTP 入口、WS 握手、WS 上行消息和 Agent 准入处的接入。user-backend 改为原样转发（计划中的 W1）在 jiuwenswarm 仓库，不在本记录内。

## 决策归属与关系

本记录是该设计的首次实施记录，没有需要续写或替代的既有 feature。设计文档的评审表把两项开发阶段提出的细化标为待确认，见“与设计的偏差”第 1、2 项；在确认之前，本记录和 spec 描述的是代码当前的行为。

## 上下文与跨边界影响

相关事实均已读代码核实：

- **身份中心**（agent-runtime `applications/manager/identity_center/`）：`GET /v1/auth/user-session` 返回 401、403 或 `{user_id, orgs}`。Gateway 用 `Authorization` 请求头和 `X-Jiuwen-Web-Surface: user` 调用它，不重试、不缓存。
- **实例授权数据**（Manager Server 发布）：Manager 库的视图 `user_access_instance_grant`，列为 `cluster_id, subject_type, subject_id, login_policy, enabled, expires_at`。Gateway 用只读账号直接读取，按自己库里的 `cluster_identity` 确定所属实例。
- **user-backend**（jiuwenclaw `enterprise_backend.py:343-375`）：目前仍然校验每个请求，并转发首段为 `api`、`gateway-api`、`file-api`、`share-api` 的路径，其中 `gateway-api/x` 改写为 `api/x`。两侧同时校验时规则相同。
- **新增的跨边界字段**：请求元数据的 `user_groups`（认证得出的组织列表）随信封的 `channel_context` 发往 AgentServer。AgentServer 对不认识的键不做处理。这个值由 Gateway 写入，不取客户端在消息里给出的同名键。

## 实际实现与开发决策

**沿用设计的部分**：判定顺序、拒绝时的状态码、实例准入规则、数据来源（直接读 Manager 库视图）、配置项的名称、WS 上行复核的三项内容和拒绝时的关闭码 1008、Agent 准入核对组织归属。

**开发中作出的选择**：

1. **用客户端模式区分场景。** 设计针对“企业版里同时启用 AgentOS 路由模式”的部署，写了“IAM 绑定的连接沿用一期路径”的处理。实现用更简单的条件：企业版且 `GATEWAY_AGENT_CLIENT_MODE=runtime` 即用户面场景（`enabled.user_plane_enabled`）。启动校验已经保证 runtime 模式不与路由器类型同时配置，所以用户面与 AgentOS 场景不会出现在同一个进程里。
2. **握手判定放在接受握手之前。** 判定放在 `web_channel_app._serve_channel_websocket` 里，握手被接受之前，这样拒绝时能返回带状态码的 HTTP 响应。握手已经被渠道注册的握手认证或扩展绑定身份时，不做用户面判定。
3. **HTTP 判定分两层。** `/api/v1` 的路由在处理函数开头判定（`web_http_routes._user_plane_guard`），流式接口才能在开始输出之前返回状态码；`dispatch_http_request` 里保留一次判定，覆盖没有带判定结果的调用。
4. **入口清单。** 设计要求动手前列出完整清单。核实结果见下表，企业文件路由和轨迹路由是设计阶段没有列出的入口，已一并接入。

   | 入口 | 身份来源（接入前） | 处理 |
   | --- | --- | --- |
   | `/api/v1` 的 Web 路由（核心、映射、工作区下载） | 请求头、query | 已接入 |
   | `/file-api/raw-file`、`/file-api/upload-obs`、`/file-api/download`（`enterprise_files.py`） | 请求头和 query，不校验 | 已接入，通过后按认证出的用户处理 |
   | `/api/trajectory/*`（`trajectory_http.py`） | `x-user-id` 或 query `user_id`，不校验 | 已接入，通过后按认证出的用户读取 |
   | `/ws`、`/ws/git` 握手 | 握手里的请求头和 query | 已接入；`/ws/git` 不要求 `bot_id`，连接身份取认证出的用户 |
   | 管理面路由（`/api/v1` 下由 Manager Server 调用） | Manager Server 自己的鉴权 | 不接入 |
   | AG-UI `/api/ag-ui/run`（需显式开启） | 自带的握手认证，没有认证时是匿名主体 | 不接入 |
   | `/api/v1/health`、`/api/v1/connection/status`、静态资源、账号登录、MCP OAuth、MCP 应用沙箱页 | 不读取用户身份 | 不接入 |

5. **依赖不可用时的关闭码。** 上行复核遇到身份中心或 Manager 库不可用时，连接以 1011 关闭，与“违反策略”的 1008 区分。设计只规定了拒绝时用 1008。
6. **上行复核的并发。** 同一连接上的消息是并发处理的。同时到达的消息共用一次进行中的复核（`WebChannel._recheck_user_plane`），复核结果不在时间上缓存。
7. **组织列表的传递方式。** 认证得出的组织列表写入请求元数据的 `user_groups` 键，HTTP 入口和 WS 入口各写一次；Agent 准入从信封的 `channel_context` 读取（`agent_authorization._authenticated_groups`）。没有这个键的请求不做组织归属核对，行为不变。
8. **启动时校验配置。** 启用了用户面认证而身份中心地址或 Manager 库配置不完整时，`assemble_services` 抛出 `UserPlaneConfigurationError`，错误信息列出缺少的变量。既有用例 `test_app_runtime_load_failure_never_constructs_websocket` 以企业版 runtime 模式启动，因此补上了这三项配置。

## 与设计的偏差

| # | 设计 | 实际做法 | 原因与影响 |
| --- | --- | --- | --- |
| 1 | 按握手是否由 IAM 绑定身份区分两种场景 | 按客户端模式区分：企业版且 runtime 模式 | 更容易判断，也不依赖部署里是否装了会绑定身份的扩展。影响：企业版 runtime 模式下，不经过 user-backend、只带身份头的调用方会被拒绝。**待确认** |
| 2 | 提到在 file-api 的中间件里接入 | 握手判定放在 `web_channel_app`；HTTP 判定在路由层和 `dispatch_http_request`；企业文件路由和轨迹路由在各自的入口接入 | 设计时没有完整入口清单。握手已由握手认证或扩展绑定身份的连接沿用原有路径，不做用户面判定。**待确认** |
| 3 | 依赖不可用时“关闭连接”，未规定关闭码 | 1008 表示拒绝，1011 表示依赖不可用 | 让客户端能区分两种情况 |
| 4 | 设计没有提到 `/ws/git` 的连接身份 | `/ws/git` 的连接身份同样取认证出的用户 | 与主连接保持一致；此前它取请求里声明的值 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-05；判定规则（配置、身份中心客户端、认证器、对账、实例准入、Manager 库查询、门禁、上行复核） | 提交 `57992c375`（基于 develop `670b1f780`），本地隔离环境，Python 3.11，SQLite 临时库代替 Manager 库 | `.venv/bin/python -m pytest tests/unit_tests/enterprise/user_plane_auth -q` | 通过 | Manager 库只用 SQLite 实际执行；PostgreSQL、MySQL 的查询分支没有在真实数据库上运行 |
| 2026-12-05；HTTP、WS 入口和 Agent 准入 | 同上 | `.venv/bin/python -m pytest tests/unit_tests/channel tests/unit_tests/gateway tests/unit_tests/extensions tests/unit_tests/enterprise tests/unit_tests/test_web_http.py tests/auth -q` | 7465 通过，14 跳过 | — |
| 2026-12-05；全量 `tests/unit_tests` | 同上 | `.venv/bin/python -m pytest tests/unit_tests -q` | 见下方“全量结果” | — |

全量结果（变基到 develop `670b1f780` 之后）：7162 通过，19 跳过，0 失败。

### 可见行为、副作用与证据有效范围

- 验证的是 Gateway 进程内的行为：用 httpx 的 ASGI 传输和伪造的握手对象调用真实的路由与握手函数，身份中心和 Manager 库用替身或 SQLite 临时库代替。
- 没有验证的部分：真实身份中心的联调、真实 Manager 库（PostgreSQL、MySQL）上的视图查询、前端对拒绝响应的正文和关闭码的处理、user-backend 与新 Gateway 串联后的端到端结果。
- 测试依赖的身份中心响应形状（`{user_id, orgs}`）和视图列名来自读 agent-runtime、jiuwenclaw 代码，没有用运行中的服务核对。这些形状变化后需要重验 `tests/unit_tests/enterprise/user_plane_auth/`。

## 验证结论

- 已证明范围：启用条件、判定顺序、每种拒绝的状态码、依赖不可用时的 503 与关闭码、三组 HTTP 入口和 WS 握手的接入、连接身份取认证结果、上行复核及其并发合并、组织列表的传递与 Agent 准入的组织归属核对、未启用时原有行为不变。
- 未覆盖或未通过的承诺：设计第 8 章要求与 user-backend 逐项比对的对照验证没有做；性能没有测量。
- 可支持的交付判断：代码可以合入。合入后行为不变，直到包含 G4 的版本在配置了身份中心地址和 Manager 库只读账号的环境上线。

## 覆盖与资料同步

- 已盘点：企业版 runtime 模式下 Gateway 上会读取客户端身份的全部 HTTP 入口和 WS 入口。
- 已检视：本记录列出的文件。
- 已验证：见上表。
- 已更新的资料：spec `S_01_user_plane_auth`；`docs/zh/reference/gateway-web-api.md` 的握手、配置开关、错误码、身份四节（英文版没有对应文档）。
- 未同步：设计文档保持开发前的内容，偏差记录在本记录。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 启用条件和“已绑定身份的握手沿用原有路径”两项细化待确认 | 开发阶段新作出的选择 | 确认前代码按本记录的方式运行 | 确认后如需调整，修改 `enabled.user_plane_enabled` 和 `web_channel_app._serve_channel_websocket` |
| W1：user-backend 改为原样转发 | 在另一个仓库，且必须等包含 G4 的 Gateway 上线后才能合并 | 目前两侧都校验，行为一致 | jiuwenswarm 仓库；P3 稳定后合并 |
| 每个请求、每条上行消息各调用一次身份中心并查询一次 Manager 库 | 设计上的取舍，与 user-backend 现在的调用次数相同 | 时延从 user-backend 转移到 Gateway | 上线前实测时延和依赖不可用时的表现 |
| 企业版里是否有不经过 user-backend、只带身份头直接调用 Gateway 的调用方 | 没有核实 | 这类调用在启用后会收到 401 | 上线前确认；存在时需要先给它们提供平台会话凭据 |
| Gateway 升级后 Manager 是否会重新写入实例标识 | 没有在环境里验证 | 读不到实例标识时实例准入返回 503 | P3 前逐个副本确认已读到自己所属的实例 |
| Manager 库只读账号的来源 | 部署方式待定 | 账号需要视图 `user_access_instance_grant` 的读取权限 | 结合部署方式确定是沿用 `WEB_SERVER_DB_USER` 指定的账号还是另建 |
| 前端是否依赖拒绝响应的正文或关闭码 | 没有核实 | WS 握手拒绝返回 `{"detail": ...}`，上行复核关闭用 1008 和 1011 | 联调时确认 |

## 实施演进与修订（发生时填写）

无。
