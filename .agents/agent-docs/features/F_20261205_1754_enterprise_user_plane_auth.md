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
3. **HTTP 判定分两层，同一请求只判定一次。** `/api/v1` 的路由在处理函数开头判定（`web_http_routes._user_plane_guard`），流式接口才能在开始输出之前返回状态码；`dispatch_http_request` 里保留一次判定，覆盖没有带判定结果的调用。结论挂在请求对象上，一次请求里的后续步骤（例如会话实时订阅）直接复用。`connection.status` 不读取用户身份，不经过判定（`enabled.user_plane_gates_method`）。
4. **入口清单。** 设计要求动手前列出完整清单。核实结果见下表，企业文件路由和轨迹路由是设计阶段没有列出的入口，已一并接入。

   | 入口 | 身份来源（接入前） | 处理 |
   | --- | --- | --- |
   | `/api/v1` 的 Web 路由（核心、映射、工作区下载） | 请求头、query | 已接入 |
   | `/file-api/raw-file`、`/file-api/upload-obs`、`/file-api/download`（`enterprise_files.py`） | 请求头和 query，不校验 | 已接入，由路由级依赖 `require_user_plane` 统一判定，通过后按认证出的用户处理 |
   | `/api/trajectory/*`（`trajectory_http.py`） | `x-user-id` 或 query `user_id`，不校验 | 已接入，通过后按认证出的用户读取 |
   | `/ws`、`/ws/git` 握手 | 握手里的请求头和 query | 已接入；`/ws/git` 不要求 `bot_id`，连接身份取认证出的用户 |
   | 管理面路由（`/api/v1` 下由 Manager Server 调用） | Manager Server 自己的鉴权 | 不接入 |
   | AG-UI `/api/ag-ui/run`（develop 自 2026-12-07 起默认启用，此前需显式开启） | 复用渠道的握手认证钩子。用户面部署没有配置钩子，主体固定为 `anonymous`，不读取请求里声明的身份 | 不接入 |
   | `/api/v1/health`、`/api/v1/connection/status`、静态资源、账号登录、MCP OAuth、MCP 应用沙箱页 | 不读取用户身份 | 不接入 |

5. **依赖不可用时的关闭码。** 上行复核遇到身份中心或 Manager 库不可用时，连接以 1011 关闭，与“违反策略”的 1008 区分。设计只规定了拒绝时用 1008。
6. **上行复核的并发。** 同一连接上的消息是并发处理的。同时到达的消息共用一次进行中的复核（`WebChannel._recheck_user_plane`），复核结果不在时间上缓存。
7. **组织列表的传递方式。** 认证得出的组织列表写入请求元数据的 `user_groups` 键，HTTP 入口和 WS 入口各写一次；Agent 准入从信封的 `channel_context` 读取（`agent_authorization._authenticated_groups`）。没有这个键的请求不做组织归属核对，行为不变。
8. **启动时校验配置。** 启用了用户面认证而身份中心地址或 Manager 库配置不完整时，`assemble_services` 抛出 `UserPlaneConfigurationError`，错误信息列出缺少的变量。既有用例 `test_app_runtime_load_failure_never_constructs_websocket` 以企业版 runtime 模式启动，因此补上了这三项配置。
9. **身份的作用域不含 `gateway_id`。** 用户取自会话，作用域里的 `group_id`、`bot_id` 取已核对的声明值。请求里的 `gateway_id` 没有可供核对的依据，下游也不按它路由或鉴权（AgentServer 只把它透传，Gateway 只用它参与同一连接的事件分组），所以不写入身份，分发层也不从请求头补进请求元数据。未启用用户面认证时行为不变。
10. **正文参与对账的范围。** 文件接口和轨迹接口只在 JSON 正文声明的大小不超过 64 KiB 时读取正文并交给判定核对。文件上传的正文由处理函数按大小上限分块读取，判定阶段不能先把它完整读进内存；超过上限的请求不读取正文，这类入口只使用认证出的用户。
11. **身份中心客户端复用连接池。** `IdentityCenterClient` 在首次调用时建立 `AsyncClient`，之后的调用复用连接，不要求每次重新建立 TCP 或 TLS 连接。会话校验的结果仍然不缓存，每次判定和每条上行消息的复核都发起一次请求。Gateway 停止时，`Services.stop()` 关闭共用门禁持有的连接池和 Manager 库的连接。

## 与设计的偏差

| # | 设计 | 实际做法 | 原因与影响 |
| --- | --- | --- | --- |
| 1 | 按握手是否由 IAM 绑定身份区分两种场景 | 按客户端模式区分：企业版且 runtime 模式 | 更容易判断，也不依赖部署里是否装了会绑定身份的扩展。影响：企业版 runtime 模式下，不经过 user-backend、只带身份头的调用方会被拒绝。2026-12-07 用户确认保持这个条件，不扩大到 `off` 部署模式 |
| 2 | 提到在 file-api 的中间件里接入 | 握手判定放在 `web_channel_app`；HTTP 判定在路由层和 `dispatch_http_request`；企业文件路由和轨迹路由在各自的入口接入 | 设计时没有完整入口清单。握手已由握手认证或扩展绑定身份的连接沿用原有路径，不做用户面判定。**待确认** |
| 3 | 依赖不可用时“关闭连接”，未规定关闭码 | 1008 表示拒绝，1011 表示依赖不可用 | 让客户端能区分两种情况 |
| 4 | 设计没有提到 `/ws/git` 的连接身份 | `/ws/git` 的连接身份同样取认证出的用户 | 与主连接保持一致；此前它取请求里声明的值 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-05；判定规则（配置、身份中心客户端、认证器、对账、实例准入、Manager 库查询、门禁、上行复核） | 分支 `feature/auth-unification-p2-g6-agent-admission`（MR !584），基于 develop `2fb958b47`，本地隔离环境，Python 3.11，SQLite 临时库代替 Manager 库 | `.venv/bin/python -m pytest tests/unit_tests/enterprise/user_plane_auth -q` | 通过 | Manager 库只用 SQLite 实际执行；PostgreSQL、MySQL 的查询分支没有在真实数据库上运行 |
| 2026-12-05；HTTP、WS 入口和 Agent 准入 | 同上 | `.venv/bin/python -m pytest tests/unit_tests/channel tests/unit_tests/gateway tests/unit_tests/extensions tests/unit_tests/enterprise tests/unit_tests/test_web_http.py tests/auth -q` | 7465 通过，14 跳过 | — |
| 2026-12-05；全量 `tests/unit_tests` | 同上 | `.venv/bin/python -m pytest tests/unit_tests -q` | 见下方“全量结果” | — |

全量结果（变基到 develop `7a0194b4a` 之后，含 2026-12-07 按 !581、!580 检视意见补充的用例、修复 ST 启动失败的用例，以及 2026-12-08 按 !582、!583 检视意见补充的用例）：7402 通过，19 跳过，0 失败。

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
- 未同步：设计文档保持开发前的内容，偏差记录在本记录。唯一的例外是 2026-12-07 按 !580 的检视意见改正了设计文档配置表里两项超时的说明，见下方修订记录。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| “已绑定身份的握手沿用原有路径”一项细化待确认（启用条件已于 2026-12-07 确认保持不变） | 开发阶段新作出的选择 | 确认前代码按本记录的方式运行 | 确认后如需调整，修改 `web_channel_app._serve_channel_websocket` |
| 企业版 `off` 部署模式下不启用本判定 | 启用条件保持“企业版且 runtime 模式”的结果，2026-12-07 用户确认 | `off` 模式的 Gateway 不在 runtime 模式，沿用原有认证；这类环境不能部署停止校验的 user-backend | 上线 W1 之前，确认目标环境的部署模式是 `routing` 或 `full` |
| W1：user-backend 改为原样转发 | 在另一个仓库，且必须等包含 G4 的 Gateway 上线后才能合并 | 目前两侧都校验，行为一致 | jiuwenswarm 仓库；P3 稳定后合并 |
| 每个请求、每条上行消息各调用一次身份中心并查询一次 Manager 库 | 设计上的取舍，与 user-backend 现在的调用次数相同 | 时延从 user-backend 转移到 Gateway。2026-12-08 起身份中心的连接池随门禁实例复用，不再每次建立连接，调用次数不变 | 上线前实测时延和依赖不可用时的表现 |
| 企业版里是否有不经过 user-backend、只带身份头直接调用 Gateway 的调用方 | 没有核实 | 这类调用在启用后会收到 401 | 上线前确认；存在时需要先给它们提供平台会话凭据 |
| Gateway 升级后 Manager 是否会重新写入实例标识 | 没有在环境里验证 | 读不到实例标识时实例准入返回 503 | P3 前逐个副本确认已读到自己所属的实例 |
| Manager 库只读账号的来源 | 部署方式待定 | 账号需要视图 `user_access_instance_grant` 的读取权限 | 结合部署方式确定是沿用 `WEB_SERVER_DB_USER` 指定的账号还是另建 |
| 前端是否依赖拒绝响应的正文或关闭码 | 没有核实 | WS 握手拒绝返回 `{"detail": ...}`，上行复核关闭用 1008 和 1011 | 联调时确认 |

## 实施演进与修订（发生时填写）

### 2026-12-07 按 !581 的检视意见加固授权数据来源

- 原结论与适用范围：`ManagerDbGrantSource` 在连接上下文之外取行；实例准入按真值判断启用标记；配置校验用一份自己维护的数据库类型清单。
- 新证据与原因：atomgit-bot 对 !581 的自动检视指出三处问题。取行放在连接归还之后，对按流式读取的驱动不可靠；启用标记若是文本或字节形式，被关闭的授权会被当成启用；类型清单与创建句柄时使用的判定不一致，`mariadb` 和 `postgres` 能建句柄却通不过配置校验。
- 最终变化：取行移到连接上下文之内；新增 `enabled_flag`，只认 `1`、`True`、`"1"` 三种启用值，与 Agent 准入的写法相同；配置校验改用创建句柄时的同一组类型判定。另在建连之后检查引擎是否就绪，没有就绪时按数据不可用处理。
- 旧结论的效力：上述三处已被替代。检视意见里“建连前先调用 `init_database()`”的建议没有采用：这个方法执行建库、建 schema 的 DDL，仓库里调用它的两处都是在初始化 Gateway 自己的库，而这里是用只读账号读取 Manager 管理的库；引擎由 `connect()` 创建，不依赖这个方法。用例固定了“建连不调用 `init_database()`”。
- 影响与同步：没有接口变化。用户文档和 spec 不需要修改。
- 验证：`tests/unit_tests/enterprise/user_plane_auth` 158 个通过（新增 32 个）；`tests/unit_tests` 全量 7194 通过，19 跳过。取行位置、查询超时、引擎缺失和不调用 `init_database()` 四项用替身验证，没有在 PostgreSQL、MySQL 上实际运行。

### 2026-12-07 按 !580 的检视意见统一状态码键名并约束超时配置

- 原结论与适用范围：认证器拒绝时把身份中心的状态码记在结论的 `extensions["session_status"]` 里，而模块 docstring 和设计文档写的是 `extensions["status"]`；设计文档的配置表把 `GATEWAY_IDENTITY_CENTER_TIMEOUT` 称为总超时；`credential_headers` 只在子模块里导出。
- 新证据与原因：维护者 mingo007 对 !580 的检视指出三处问题。键名与文档不一致，按文档读取结论的接入处取不到状态码。`httpx.Timeout` 的第一个参数只约束读、写和连接池阶段，建立连接单独计时，一次调用的最坏耗时是两项之和；连接超时配置得更大时，实际行为与“总超时”的说法相反。`credential_headers` 没有从包导出，调用方只能按子模块路径导入。
- 最终变化：`STATUS_KEY` 的取值改为 `status`，代码与设计文档一致；接入处 `user_plane_gate` 通过这个常量读取，不受影响。`missing_configuration()` 报出“连接超时大于 `GATEWAY_IDENTITY_CENTER_TIMEOUT`”的配置，启用用户面认证时进程因此不启动；设计文档配置表、spec 和用户文档写明该值只约束等待应答的阶段。`credential_headers` 加入包的导入和 `__all__`。
- 旧结论的效力：上述三处已被替代。
- 影响与同步：拒绝结论经 `to_auth_result()` 透出时，状态码所在的键由 `session_status` 变为 `status`；除接入处外没有其他读取方。超时取值矛盾的部署在启动时失败，不再带着相反的取值运行。已同步设计文档配置表、spec `S_01_user_plane_auth` 第 2、4 节和 `docs/zh/reference/gateway-web-api.md` 的配置开关一节。
- 验证：`tests/unit_tests/enterprise/user_plane_auth` 在 G2 的提交上 55 个通过（新增 5 个），在整条分支栈的末端 223 个通过；`tests/unit_tests` 全量在变基到 develop `d159a184e` 之后 7301 通过，19 跳过。本地全量是串行执行的。

### 2026-12-07 确认启用条件，并修复未安装 openjiuwen_runtime 时启动失败

- 原结论与适用范围：启用条件（企业版且 runtime 模式）标为待确认；启动时导入本包校验配置，包内 `grants.py` 和 `settings.py` 在模块级导入 `openjiuwen_runtime`。
- 新证据与原因：用户确认启用条件保持不变，不扩大到 `off` 部署模式。ST 流水线显示，没有安装 `openjiuwen_runtime` 的环境里 Gateway 启动后以退出码 70 退出：`application/services.py` 在启动时导入本包的 `enabled` 模块，包的 `__init__` 随之带入这两个模块的模块级导入。`enabled.py` 的约定是只在函数内部导入其他模块，避免未启用的部署依赖企业版的包，这两处导入的位置违背了这个约定。
- 最终变化：启用条件不变。`grants.py` 里的句柄类型和数据库类型判定、`settings.py` 里的数据库类型判定和 `.env` 加载函数，改为在使用它们的函数内部导入。判定规则、错误码和配置项都没有改动。
- 旧结论的效力：启用条件的“待确认”标记已被替代；其余结论不变。
- 影响与同步：未启用用户面认证的部署不再要求安装 `openjiuwen_runtime`；启用它的部署行为不变。部署模式为 `off` 的企业版环境不启用本判定，不能部署停止校验的 user-backend；这一点已写入 spec 第 1.2、5 节和用户文档。
- 验证：新增用例“没有 `openjiuwen_runtime` 时包仍可导入”。本地屏蔽这个包后启动 Gateway：修复前的提交以退出码 70 退出；修复后 `st_test/testcases_gateway/test_gateway_forward_passthrough.py` 的 278 个用例通过，`test_gateway_ws_handshake.py` 的 2 个用例通过。`tests/unit_tests` 全量在变基到 develop `b7399f4ea` 之后于本地串行运行，7334 通过，19 跳过。CI 上 !581 到 !584 的 ST 测试已通过（2026-12-07 17:37 的结果）。

### 2026-12-08 按 !582 的检视意见调整用户面入口

- 原结论与适用范围：文件接口的四个处理函数各自调用判定；会话实时订阅的两个步骤各判定一次；`/api/v1/connection/status` 经由 `_unary` 进入判定；身份的作用域带有请求头里的 `gateway_id`；文件接口和轨迹接口不读取正文；cron live 的订阅范围取自原始请求头。
- 新证据与原因：维护者 mingo007 对 !582 的检视指出这些问题。`connection/status` 是就绪探针，与 health 同组，不读取用户身份；此前的实现让它返回 401，与本记录入口清单里“不接入”的结论不一致，属于实现遗漏。`gateway_id` 在下游只被透传或用于同一连接的事件分组，不是路由或鉴权的依据，而身份带有已核对的标记。
- 最终变化：文件接口改由路由级依赖 `require_user_plane` 统一判定，拒绝时抛出 `UserPlaneRejected`，由应用上的异常处理器按状态码返回；`_user_plane_guard` 把结论挂在请求对象上，同一请求只判定一次；`enabled.user_plane_gates_method` 列出不经过判定的方法，目前只有 `connection.status`；身份的作用域不再包含 `gateway_id`，分发层也不再从请求头把它补进请求元数据；文件接口和轨迹接口把声明大小不超过 64 KiB 的 JSON 正文交给判定；`/api/v1/cron/runs/live` 的订阅范围取认证出的身份；`get_user_plane_gate` 的文档字符串写明配置在首次构造后固定。
- 旧结论的效力：入口清单里 `connection/status` 不接入的结论不变，实现现在与它一致。其余上述结论已被替代。
- 影响与同步：未启用用户面认证时行为不变。`/api/v1/connection/status` 在启用后保持开放。请求里的 `gateway_id` 不再随用户面身份传给下游。已同步 spec `S_01_user_plane_auth`（不变量、经过判定的入口、通过判定后的身份）和 `docs/zh/reference/gateway-web-api.md` 中列出经过判定的路径的两处。
- 没有采用的检视建议：对 `gateway_id` “填入自身实例身份”或“与当前实例核对”。请求里的 `X-Gateway-Id` 与 Gateway 的集群标识是否同一含义没有依据，而下游也不按它路由。维护者对 `bot_id` 归属的提问以说明回复：user-backend 在入口按 Manager 库 Agent 视图的规则核对 `bot_id`，二期按设计把 Agent 归属的核对放在 Agent 准入处（见“组织列表的传递方式”一项和 MR !584 的说明），入口只做声明值核对、是否携带 `bot_id` 的检查和实例准入。
- 验证：新增 11 个用例。MR !582 的测试选择 525 个通过；全量 `tests/unit_tests` 在 G4 的提交 `c107cba12` 上 7317 通过，19 跳过。

### 2026-12-08 按 !583 的检视意见复用身份中心的连接

- 原结论与适用范围：`IdentityCenterClient` 每次调用都新建 `AsyncClient`；工作区下载路由只有分发层的判定用例，没有从路由到状态码的用例。
- 新证据与原因：维护者指出，每批上行消息的复核都要调用身份中心，每次新建连接意味着每批消息都多一次 TCP 或 TLS 往返，并放大身份中心的负载。工作区下载路由是唯一只靠分发入口判定的路由，缺少用例固定它把自己的路径和 query 交给判定。
- 最终变化：`IdentityCenterClient` 在首次调用时建立 `AsyncClient` 并复用，新增 `aclose`。`UserPlaneGate.aclose` 关闭身份中心的连接池和 Manager 库的连接，`close_user_plane_gate` 丢弃共用实例，`Services.stop()` 在用户面认证启用时调用它。新增工作区下载路由的用例，覆盖 401、403、503 三种结论。
- 旧结论的效力：上述两处已被替代。会话校验结果不缓存、每条上行消息复核一次的结论不变。检视意见里“对复核结果增加秒级短 TTL 缓存”的建议没有采用：设计要求撤销的授权最迟在下一条消息生效，缓存会改变这一语义，属于设计层面的取舍。
- 影响与同步：调用次数不变，连接建立次数减少。已同步 spec 第 2 节和第 5 节。
- 验证：`tests/unit_tests/enterprise/user_plane_auth` 新增连接池的 4 个用例和门禁关闭的 3 个用例；全量 `tests/unit_tests` 在 G5 的提交 `163a8698f` 上 7344 通过，19 跳过；在整条分支栈的末端（G6 的文档提交之前）7357 通过，19 跳过。

### 2026-12-08 变基到 develop `7a0194b4a`，组织列表改经 `extra` 交给 `build_message_metadata`

- 原结论与适用范围：WS 入口和 HTTP 入口分别调用 `apply_routing_metadata` 和 `apply_agent_identity_metadata` 写请求元数据，组织列表与其他入口键一起放在传给它们的字典里。
- 新证据与原因：!582 合入之后，develop 合入了 !589。!589 把交互式入口写入请求元数据的代码统一为 `build_message_metadata`，与 G6 写入组织列表的三处代码（`common/request_identity.py`、`web_connect.py`、`web_http_dispatch.py`）重叠，!583 和 !584 因此显示冲突。
- 最终变化：G6 在这三处的改动按 !589 之后的写法重新应用。入口照 !589 调用 `build_message_metadata`，组织列表放在它的 `extra` 参数里；`USER_GROUPS_METADATA_KEY` 的定义和导出与 !589 新增的两个常量并列。G6 其余文件的内容没有变化。
- 旧结论的效力：判定规则和“组织列表的传递方式”一项的结论不变，`user_groups` 仍是请求元数据的顶层键，客户端给出的同名键仍不生效。被替代的只有写入的写法。
- 影响与同步：没有行为变化，spec 和用户文档不需要修改。
- 提交号的对应：本记录此前的修订记录引用的是变基前的提交号。G4 的 `c107cba12` 已随 !582 合入 develop，内容为 `434718a5f`（合并提交 `9d86da161`）；G5 的 `163a8698f` 现为 `6ffce19a3`；G6 的 `49f4d7eda`、`33ca5c8ec`、`947c29970` 现为 `cb32faf9d`、`79bf81d1e`、`68ee1f5a0`。
- 验证：G5 的末端 `6ffce19a3` 上，MR !583 的测试选择（`tests/unit_tests/enterprise/user_plane_auth`、`test_web_handshake_user_plane.py`、`test_web_http_user_plane.py`）274 个通过，全量 `tests/unit_tests` 7389 通过，19 跳过；G6 的末端 `68ee1f5a0` 上，MR !584 的测试选择（`test_runtime_tenant_and_admission.py` 与上面两个入口用例文件）115 个通过，全量 7402 通过，19 跳过。全量在本地串行执行。

### 2026-12-08 把组织列表的两个 WS 入口用例移到文件中段

- 原结论与适用范围：`TestMessageMetadata` 的两个用例放在 `tests/unit_tests/channel/test_web_handshake_user_plane.py` 的末尾，`json` 在模块级导入。
- 新证据与原因：!583 合入 develop 时会压缩成一个提交（!580 到 !582 都是这样合入的）。此后合并 !584 时以 develop 为基准做三方合并，这两个用例所在的文件末尾和 `import json` 所在的导入区，正是 !583 在同一文件里新增内容的位置，两边新增的内容不同，合并会冲突。在本地按这个顺序模拟合并，复现了该文件的冲突。
- 最终变化：两个用例移到握手用例之后、连接用例之前；`json` 改为在两个用例内导入。用例的内容和断言没有变化，产品代码没有变化。
- 旧结论的效力：验证结论不变。
- 影响与同步：!583 合入之后，本分支不需要再变基就可以合并。本地按“develop 加上压缩后的 !583，再合并本分支”的顺序模拟，合并没有冲突，合并结果与本分支的内容一致。
- 验证：MR !584 的测试选择 115 个通过；全量 `tests/unit_tests` 7402 通过，19 跳过。

### 2026-12-09 无组织用户的组织归属

- 原结论与适用范围：组织归属规则与 user-backend 相同，身份中心返回的组织里 `group_id` 为 `__none__` 的项不计入。适用范围是企业版 runtime 模式下的全部用户面入口和 Agent 准入。
- 新证据与原因：user-backend 对不属于任何组织的用户使用占位组织 `__none__`，界面上显示为“无组织”。它的 `User.groups` 在用户没有组织时返回这个占位组织，Agent 列表按它匹配，请求里的 `group_id` 也是它。二期把 `__none__` 过滤之后，无组织用户的组织列表为空，声明 `group_id=__none__` 的请求按“声明的组织不在用户的组织列表里”被拒绝（403 `GROUP_NOT_MEMBER`）。Agent 列表仍由 user-backend 生成，这类用户看到的 Agent 都归在占位组织下，所以他们无法使用任何 Agent。对照用例只覆盖了“组织属于或不属于用户”，没有覆盖“用户没有组织”。
- 最终变化：认证器写入身份的组织列表，在用户不属于任何组织时为占位组织 `__none__`（`identity_center.membership_groups`）。组织归属核对据此接受 `group_id=__none__`，其他组织仍然拒绝；实例授权只按真实组织查询，占位组织不参与。设计文档里身份中心响应的说明和评审表、规约第 2 章和 3.6、3.7 节、用户文档的错误码说明已同步。
- 旧结论的效力：除无组织用户外，判定规则不变。有组织的用户声明 `__none__` 仍然被拒绝，与 user-backend 相同。
- 影响与同步：修复记录见 bugfix `B_20261209_1710_user-plane-no-organization-admission`。
- 验证：受影响的 4 组测试 368 个通过；全量 `tests/unit_tests` 7526 个通过，17 个跳过。
