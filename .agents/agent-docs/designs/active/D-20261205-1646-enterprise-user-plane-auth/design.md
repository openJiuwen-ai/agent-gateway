---
id: D-20261205-1646-enterprise-user-plane-auth
title: 企业版用户面认证与准入收进 Gateway 设计方案
slug: enterprise-user-plane-auth
status: in-development
stage: active
author: yechenzhen
author_email: yechenzhen1@huawei.com
reviewers: [yechenzhen]
created: 2026-12-05
updated: 2026-12-09
domain: security
modules: [enterprise, channel_manager, extensions]
tags: [auth, enterprise, user-plane]
scope: 企业版用户面的平台会话认证、声明身份对账、实例准入，以及 Agent 准入的组织归属校验；AgentOS 场景与个人版不在范围内
plan: 工作区文档 agentos-auth-unification-phase2-impl.md（二期实现计划，G2 到 G6）
related: []
approved-date: 2026-12-05
type: D
files: []
---

# 企业版用户面认证与准入收进 Gateway 设计方案

## 1. 设计定位与阅读说明

企业版的用户请求目前由 user-backend（部署名 jiuwenswarm-web-server）认证和准入，Gateway 只信任它传来的身份头。本方案把这三件事移到 Gateway：校验平台会话、核对客户端声明的身份、确认用户获准使用本实例。移完之后 Gateway 成为用户面鉴权的唯一判定点，user-backend 只负责选择实例和转发请求。

本文是开发前的方案。第 2 章说明要改变的行为，第 4 章说明关键取舍，第 5 章给出实现结构，第 8 章给出验证的通过条件。实际实施和验证结果记录在关联的 feature 中。本文是鉴权归一工作的二期，一期建立的统一身份契约、门禁接口和授权接口是本方案的底座。

## 2. 背景、目标与范围

### 2.1 背景与问题

已核实的事实（agent-gateway develop `26ccce6ed`、jiuwenclaw develop `e3d5b3e0d`、agent-runtime develop `25308b73`）：

- user-backend 是 Gateway 前面的反向代理。每个 HTTP 请求和每次 WS 握手，它都做五步：调身份中心校验会话；核对客户端声明的 `user_id`、`group_id`、`bot_id`；要求部分路径必须带 `bot_id`；读 Manager 数据库的视图判断实例准入和 Agent 准入；转发时把 `X-User-Id` 替换成认证出的用户。每条 WS 上行消息转发前，它重新校验会话并重新判断准入。
- Gateway 企业入口目前的做法是信任声明。`TrustedHeaderAuthenticator` 不做验证，来源被信任时直接采用 `X-User-Id`（`channel_manager/web/trusted_header_authenticator.py`）。
- 两个接入点（`web_http_dispatch.py` 的 `dispatch_http_request`、`web_connect.py` 的 `_connection_handler`）拿到门禁结论后直接读取身份，不检查结论是不是放行。
- 身份中心是独立服务，代码在 agent-runtime 的 `applications/manager/identity_center/`。`GET /v1/auth/user-session` 先在本地验签令牌，再读身份库确认用户启用，返回用户标识和组织列表。它使用的数据库（`IDENTITY_DB_*`）与 Manager 的管理库（`MANAGER_DB_*`）是两个库。
- 实例授权保存在 Manager 的管理库。Manager 启动时创建只读视图 `user_access_instance_grant`，并把读取权限授予一个只读账号。
- Gateway 能从自己库里的 `cluster_identity` 表读到自己所属的实例（`config/cluster_identity.py`）。

由此带来的问题：鉴权判定分散在两个组件里，两边对 Agent 准入的规则并不相同；不经过 user-backend 直接访问 Gateway 的请求，凭一个被信任的 `X-User-Id` 就能通过。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| 企业版用户面的 HTTP 请求 | user-backend 校验并准入，Gateway 信任 `X-User-Id` | Gateway 校验平台会话、核对声明身份、确认实例准入；用户取自会话 |
| 企业版用户面的 WS 握手 | 同上 | 同上。被拒绝时在握手被接受之前返回 401 或 403 |
| WS 连接上的每条上行消息 | user-backend 重新校验会话和准入 | Gateway 用握手时的凭据重新校验会话，重新确认实例准入；失败时不转发并关闭连接 |
| 客户端声明的 `user_id` 与会话用户不一致 | user-backend 返回 403 | Gateway 返回 403 |
| 没有实例授权，或被拒绝授权 | user-backend 返回 403 | Gateway 返回 403 |
| 身份中心或 Manager 库不可用 | user-backend 返回 503 | Gateway 返回 503，不当成拒绝，也不放行 |
| Agent 资源过期、被禁用或被删除后的只读方法 | 两边都判定，user-backend 在前，一律拒绝 | 只由 Gateway 判定：只读方法和 `session.delete` 放行，其余拒绝 |
| Agent 规则中出现 `bot_id` | user-backend 匹配时固定传空 | Gateway 用真实的 `bot_id` 匹配 |
| WS 上行消息复核失败 | user-backend 关闭连接，关闭码 1000 | Gateway 关闭连接，关闭码 1008 |
| AgentOS 场景 | 用令牌调 IAM 校验 | 不变 |
| 个人版 | 不经过本方案 | 不变 |

### 2.3 本次范围与非目标

- 本次包含：平台会话认证器；声明身份对账；实例准入判定及其数据来源；HTTP 入口、WS 握手和 WS 上行消息三处的接入；Agent 准入的组织归属校验；新增配置和用户文档。
- 本次不包含：实例选择（仍在 user-backend）；user-backend 的改动（另一个仓库，在本方案的 Gateway 部分上线并稳定之后进行）；在 Gateway 新增实例授权表或让 Manager 推送实例授权；本地验签替代在线校验；AgentOS 场景。

## 3. 设计约束、假设与待决问题

- 已确认约束与依赖：
  - 一期的身份契约、门禁接口和授权接口的形状不变，本方案只新增认证器、判定和数据来源。
  - 不新增部署开关。企业用户面改用新认证器随版本生效，靠部署顺序切换：Gateway 先上线，此时 user-backend 仍在校验；稳定之后 user-backend 再停止校验。
  - 依赖故障（身份中心或 Manager 库不可用）既不是拒绝也不是放行，沿用各入口现有的故障语义。
  - Gateway 新增两项必填配置：身份中心地址；Manager 数据库的只读连接。
- 关键假设：
  - 企业版用户面的 Gateway 以 runtime 模式运行（`GATEWAY_AGENT_CLIENT_MODE=runtime`）。启动校验拒绝 runtime 模式与路由器类型同时配置，也拒绝个人版使用 runtime 模式（`agent_client_mode.py`），所以 AgentOS 路由模式与用户面不会出现在同一个 Gateway 上。核实方式：核对目标环境的部署配置。
  - Gateway 在处理请求之前已经读到自己所属的实例。这一行由 Manager 的全量同步写入，是现有机制。核实方式：在环境中升级 Gateway 后查看日志。
- 待决问题：
  - user-backend 转发范围内的 HTTP 入口是否已全部覆盖。已确认 `dispatch_http_request` 和文件接口两处；需要在开发时逐一核对，见第 6 章。
  - 前端是否依赖被拒绝响应的正文。本方案保持状态码不变，正文沿用 Gateway 现有的格式。

## 4. 总体方案与设计取舍

### 4.1 方案概览

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant U as user-backend
    participant G as Gateway
    participant I as 身份中心
    participant M as Manager 数据库
    B->>U: 请求
    U->>G: 选实例后转发（保留 Authorization 和 Cookie）
    G->>I: GET /v1/auth/user-session
    I-->>G: 用户与组织列表
    Note over G: 核对声明的 user_id / group_id / bot_id
    G->>M: 查询视图 user_access_instance_grant
    M-->>G: 本实例的授权行
    Note over G: 确认实例准入后按原有路径路由
```

Gateway 新增一个企业版包 `agent_gateway/enterprise/user_plane_auth/`，包含四个部分：

1. **平台会话认证器** `PlatformSessionAuthenticator`：实现一期的 `GateAuthenticator`，调身份中心校验凭据，得出已验证的用户和组织列表。
2. **声明身份对账**：收集请求头、query 和 JSON 正文里对三个身份字段的声明，检查它们互相一致，并与认证结果一致。
3. **实例准入判定** `InstanceAdmissionAuthorizer`：实现一期的 `Authorizer`，通过一个可替换的数据来源读取实例授权并判定。
4. **用户面门禁** `UserPlaneGate`：把前三步按固定顺序组合起来，供 HTTP 入口、WS 握手和 WS 上行复核三处调用。

三个接入位置：

- **HTTP**：`dispatch_http_request` 在解析身份之前调用用户面门禁。文件接口的中间件也调用它。被拒绝时向出站对象写入一个合成的响应帧，由调用方按原有的错误码到状态码的映射返回。
- **WS 握手**：`web_channel_app.py` 在握手被接受之前调用用户面门禁。被拒绝时直接返回带状态码的 HTTP 响应。通过后，把认证出的身份绑定到连接上。
- **WS 上行消息**：`_handle_raw_message` 的开头调用用户面门禁的复核方法。

### 4.2 关键决策

#### D-01 用“企业版且 runtime 模式”判定用户面场景

- 选择与依据：只有 `is_enterprise()` 为真并且 `read_agent_client_mode()` 等于 `runtime` 时，三个接入位置才启用用户面门禁。依据是第 3 章的关键假设：启动校验保证 runtime 模式只在企业版可用，并且不与路由器类型共存。
- 代价与成立条件：如果将来出现“企业版、路由器模式、同时承载用户面”的部署，这个判定需要重新评估。
- 实现体现：`user_plane_auth.enabled.py` 的 `user_plane_enabled()`；三处接入都先调用它。
- 相关候选：只按企业版判定（R-03）。
- 确认依据：2026-12-05 在工作会话中确认，用户同意按二期实现计划实施。

#### D-02 认证器写成原生代码，实现一期的门禁接口

- 选择与依据：`PlatformSessionAuthenticator` 是 Gateway 自身的 Python 类，由接入位置通过 `UnifiedGate` 调用。依据是扩展包的出站请求默认超时 3 秒、上限 5 秒，允许访问的主机名单默认为空（`extensions_v2/config.py`），而身份中心的超时是 15 秒；扩展点位也不覆盖全部入口。
- 代价与成立条件：认证代码位于 Gateway 核心仓库，需要通过上游检视。
- 实现体现：`platform_session_authenticator.py`。
- 相关候选：实现为扩展包（R-01）。

#### D-03 实例授权先直接读 Manager 库的视图，读取放在可替换的接口后面

- 选择与依据：`InstanceGrantSource` 只约定“取出授权给某用户或某几个组织的有效行”。现在的实现 `ManagerDbGrantSource` 查询 Manager 库的视图 `user_access_instance_grant`，与 user-backend 今天的做法相同。判定规则只写一次，不依赖数据来自哪里。
- 代价与成立条件：Gateway 的准入依赖 Manager 库在线，库不可用时返回 503，与 user-backend 现在相同。Gateway 需要 Manager 库的只读连接配置。是否改成“Manager 推送、Gateway 读本地表”，在本次迁移完成之后另行决定；届时只需要新增一个数据来源实现。
- 实现体现：`grants.py`、`instance_admission.py`。
- 相关候选：Manager 推送本地副本（R-02）。
- 确认依据：2026-12-05 在工作会话中确认（二期实现计划决定记录第 9 项）。

#### D-04 WS 握手的检查放在握手被接受之前

- 选择与依据：一期的 WS 接入点位于 `_connection_handler`，它运行时握手已经被接受，只能关闭连接，无法返回 HTTP 状态码。要保留“被拒绝返回 401 或 403”的行为，检查必须放在 `web_channel_app.py` 中握手被接受之前。
- 代价与成立条件：`_connection_handler` 不再自己做用户面的认证，改为使用握手阶段绑定到连接上的身份。
- 实现体现：`web_channel_app.py` 的握手流程；`ws_connection_adapter.py` 新增的绑定属性。

#### D-05 依赖故障用专用异常表达

- 选择与依据：门禁的结论只有放行和拒绝两种。身份中心或 Manager 库不可用时，抛出 `UserPlaneUnavailable`，由接入位置按各自的故障语义处理：HTTP 返回 503，WS 握手返回 503，WS 上行复核时关闭连接。
- 代价与成立条件：接入位置必须捕获这个异常，不能让它变成 500。
- 实现体现：`user_plane_gate.py`、三处接入的异常处理。

#### D-06 已确认的行为差异

收敛之后以 Gateway 的规则为准，下列四处与 user-backend 今天的行为不同，均于 2026-12-05 确认：

- Agent 资源过期、被禁用或被删除后，只读方法和 `session.delete` 仍然放行。
- Agent 规则中的 `bot_id` 用真实值匹配。
- 入口阶段对 `bot_id` 的要求保留。
- WS 上行复核失败时的关闭码是 1008。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-02 实现为扩展包 | 认证逻辑放在扩展包中，通过扩展点位挂载 | 出站请求的超时上限是 5 秒，低于身份中心的 15 秒；点位不覆盖全部入口；握手点位的拒绝在超时或出错时不生效 | 扩展运行时放宽出站限制，并且所有入口都有可靠的点位 |
| R-02 / D-03 Manager 推送本地副本 | Gateway 读自己库里的实例授权表，不依赖 Manager 库在线 | 需要新增表、接收接口，并改动 Manager 的每个写入口；上线前必须把存量授权同步到每个副本。本次先直接读库，推送方案保留 | 迁移完成后，如果需要 Gateway 的准入不依赖 Manager 库在线 |
| R-03 / D-01 只按企业版判定场景 | 企业版一律启用用户面门禁 | 企业版加路由器模式没有被启动校验禁止，这种部署下用 IAM 令牌的连接会被要求提供平台会话 | 确认不存在这种部署，或者启动校验改为禁止这种组合 |
| R-04 / D-04 在 `_connection_handler` 里检查 | 沿用一期的接入位置 | 握手已被接受，只能以关闭码 1008 拒绝，无法返回 401 或 403 | 客户端可以接受以关闭连接代替 HTTP 状态码 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

| 模块 | 职任 |
| --- | --- |
| `user_plane_auth/enabled.py` | 判断是否启用用户面门禁，以及入口阶段是否必须带 `bot_id` |
| `user_plane_auth/settings.py` | 读取身份中心地址、超时和 Manager 库连接配置 |
| `user_plane_auth/identity_center.py` | 调用身份中心的会话接口，把响应归为通过、拒绝、不可用三种结果 |
| `user_plane_auth/platform_session_authenticator.py` | 从请求中取凭据，调用身份中心，产出一期的门禁结论 |
| `user_plane_auth/reconciliation.py` | 收集并核对客户端声明的身份字段 |
| `user_plane_auth/grants.py` | 实例授权的数据来源接口，以及读 Manager 库视图的实现 |
| `user_plane_auth/instance_admission.py` | 实例准入的判定规则，实现一期的 `Authorizer` |
| `user_plane_auth/user_plane_gate.py` | 按固定顺序组合以上步骤，供三个接入位置调用 |

关键不变量：

- 用户面请求的用户标识只来自身份中心的响应，不来自客户端的声明。
- 客户端对 `user_id`、`group_id`、`bot_id` 的声明值彼此一致，并且与认证结果一致，请求才会通过。
- 没有有效的实例授权时，请求被拒绝。读取授权数据失败时，请求不被放行。
- 认证所需的凭据只在内存中使用，不写入日志。
- AgentOS 场景和个人版不经过用户面门禁。

### 5.2 关键类与函数设计

#### 5.2.1 关键类定义与说明

| 类名 / 所属模块 | 变更类型与可见范围 | 职责与边界 | 继承 / 实现 / 组合关系 |
| --- | --- | --- | --- |
| `enterprise.user_plane_auth.platform_session_authenticator.PlatformSessionAuthenticator` | 新增；公开 | 从请求头或 cookie 取凭据，调身份中心，产出 `GateDecision` | 实现一期的 `GateAuthenticator` |
| `enterprise.user_plane_auth.identity_center.IdentityCenterClient` | 新增；公开 | 发送 `GET /v1/auth/user-session`，归类响应 | 组合 `httpx.AsyncClient` |
| `enterprise.user_plane_auth.grants.ManagerDbGrantSource` | 新增；公开 | 查询 Manager 库的视图，返回授权行 | 实现 `InstanceGrantSource` |
| `enterprise.user_plane_auth.instance_admission.InstanceAdmissionAuthorizer` | 新增；公开 | 按授权行判定用户是否获准使用本实例 | 实现一期的 `Authorizer` |
| `enterprise.user_plane_auth.user_plane_gate.UserPlaneGate` | 新增；公开 | 组合认证、对账、准入三个步骤 | 组合以上各类 |

##### `PlatformSessionAuthenticator`

- 类定义：`scenario = "enterprise-user-plane"`；`authenticate_http`、`authenticate_handshake`、`authenticate_frame` 三个方法。
- 构造与生命周期：`PlatformSessionAuthenticator(client: IdentityCenterClient)`。不持有连接，每次调用由 `IdentityCenterClient` 发起一次请求。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async authenticate_http(request: GateRequest) -> GateDecision` | 处理 HTTP 请求或 WS 握手时调用 | `request.headers` 是原始请求头。没有凭据时返回拒绝；身份中心返回 401 或 403 时返回拒绝并在 `extensions["status"]` 中带上状态码；通过时返回的身份中 `user_id` 取响应值，`extensions["groups"]` 是组织归属核对用的组织列表；用户不属于任何组织时只有占位组织 `__none__` | 身份中心不可用时抛出 `IdentityCenterUnavailable` |
| `async authenticate_frame(request: GateRequest) -> GateDecision` | WS 上行消息复核时调用 | 凭据取自 `request.connection_user_id` 以外的连接状态，由 `UserPlaneGate` 传入 | 同上 |

##### `IdentityCenterClient`

- 类定义：`IdentityCenterClient(base_url: str, *, timeout: float, connect_timeout: float, transport=None)`。
- 构造与生命周期：按配置构造；`transport` 供测试替换。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async user_session(authorization: str) -> IdentityCenterUser` | 每次认证调用一次 | 返回 `user_id` 和 `groups`（组织标识到显示名称的映射） | 401、403 抛 `IdentityCenterDenied`；超时、网络错误、5xx、响应不是 JSON、缺少字段抛 `IdentityCenterUnavailable` |

##### `ManagerDbGrantSource`

- 类定义：`ManagerDbGrantSource(settings: UserPlaneSettings)`。
- 构造与生命周期：首次查询时建立连接，之后复用；进程退出时随事件循环关闭。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async active_grants(user_id: str, org_ids: Collection[str]) -> list[GrantRow]` | 每次实例准入判定调用一次 | 返回授权给该用户或其组织的、启用且未过期的行 | 查询超过 5 秒或出错时抛 `GrantsUnavailable`；没有读到本实例标识时同样抛出 |

##### `InstanceAdmissionAuthorizer`

- 类定义：`name = "enterprise.instance_admission"`。
- 构造与生命周期：`InstanceAdmissionAuthorizer(source: InstanceGrantSource)`。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async evaluate(request: AuthorizationRequest) -> AuthorizationDecision` | 每次实例准入判定调用一次 | `request.principal` 是认证得出的身份，组织列表取自 `extensions["groups"]`；占位组织 `__none__` 不参与授权查询。有允许的授权时返回允许；否则返回拒绝 | 数据不可用时返回 `Outcome.ERROR` |

##### `UserPlaneGate`

- 类定义：组合 `PlatformSessionAuthenticator`、对账函数和 `InstanceAdmissionAuthorizer`。
- 构造与生命周期：`UserPlaneGate(settings, *, client=None, source=None)`；两个可选参数供测试替换。

| 关键方法签名 | 职责与调用条件 | 参数与返回值说明 | 异常与副作用 |
| --- | --- | --- | --- |
| `async decide_http(facts: HttpFacts) -> UserPlaneVerdict` | HTTP 入口在解析身份之前调用 | `facts` 包含路径、多值 query、原始请求头和请求正文里的声明值。返回的结论带有放行时的身份，或拒绝时的状态码、错误码和说明 | 依赖不可用时抛 `UserPlaneUnavailable` |
| `async decide_handshake(facts: HandshakeFacts) -> UserPlaneVerdict` | WS 握手被接受之前调用 | `facts` 包含路径、多值 query 和原始请求头 | 同上 |
| `async recheck(state: ConnectionState) -> UserPlaneVerdict` | 每条 WS 上行消息转发之前调用 | 用握手时的凭据重新认证，重新确认实例准入，并确认握手时确定的 `group_id` 仍属于用户的组织 | 同上 |

#### 5.2.2 关键函数定义与说明

| 函数 / 所属模块 | 完整签名与变更类型 | 职责与调用方 | 输入输出及行为约束 |
| --- | --- | --- | --- |
| `enterprise.user_plane_auth.enabled.user_plane_enabled() -> bool` | 新增；同步 | 三处接入位置在处理请求前调用，决定是否启用用户面门禁 | 企业版且 runtime 模式时为真 |
| `enterprise.user_plane_auth.reconciliation.declared_scope(header_values, query_values, body) -> dict[str, str]` | 新增；同步 | 收集三个身份字段的全部声明值 | 空值不计；同一字段出现不同的值时抛 `ScopeConflict` |
| `enterprise.user_plane_auth.reconciliation.check_declared(declared, user_id, groups) -> str` | 新增；同步 | 核对声明值与认证结果 | 返回空串表示通过，否则返回错误码 |
| `enterprise.user_plane_auth.instance_admission.admitted(rows, user_id, org_ids, now) -> bool` | 新增；同步 | 实例准入的判定规则 | 拒绝优先：允许的集合减去拒绝的集合，剩下为空即不通过 |
| `enterprise.user_plane_auth.enabled.bot_id_required(path) -> bool` | 新增；同步 | 判断入口阶段是否必须带 `bot_id` | 路径是 `api/v1/sessions`，或以 `api/v1/chat/`、`api/v1/sessions/` 开头时为真；WS 的路径不是 `git` 时为真 |

### 5.3 接口定义与消息契约

| 入口 / 消息 | 调用方 / 消费者 | 输入与成功结果 | 失败语义 |
| --- | --- | --- | --- |
| `GET {身份中心地址}/v1/auth/user-session` | Gateway 调用身份中心 | 请求头 `Authorization` 和 `X-Jiuwen-Web-Surface: user`。成功返回 200，正文含 `user_id` 和 `orgs` | 401、403 表示会话无效；其他情况按不可用处理 |
| 视图 `user_access_instance_grant` | Gateway 的 `ManagerDbGrantSource` | 列：`cluster_id`、`subject_type`、`subject_id`、`login_policy`、`enabled`、`expires_at`。按 `cluster_id` 等于本实例、主体为该用户或其组织查询 | 查询失败或超时按不可用处理 |

身份中心响应正文的字段：

| 字段 | 类型、必填与默认值 | 约束 | 语义与作用域 |
| --- | --- | --- | --- |
| `user_id` | 字符串，必填 | 非空 | 已认证的用户标识 |
| `orgs` | 列表，必填 | 每项含 `group_id`，可含 `display_name` | 用户当前所属的组织；`group_id` 为 `__none__` 的项不计入组织。用户没有任何组织时，组织归属核对使用占位组织 `__none__`，与 user-backend 相同 |

### 5.4 配置与能力控制

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GATEWAY_IDENTITY_CENTER_URL` | 空 | 身份中心的地址。启用用户面门禁时必填，缺失时 Gateway 启动报错 |
| `GATEWAY_IDENTITY_CENTER_TIMEOUT` | 15 | 等待身份中心应答的超时，单位秒。它约束读、写和连接池阶段，不是一次调用的总耗时上限 |
| `GATEWAY_IDENTITY_CENTER_CONNECT_TIMEOUT` | 5 | 建立连接的超时，单位秒。不得大于 `GATEWAY_IDENTITY_CENTER_TIMEOUT`，取值相反时启用用户面门禁的 Gateway 启动报错；一次调用的最坏耗时是这两项之和 |
| `GATEWAY_MANAGER_DB_TYPE` | 空 | Manager 库的类型：`sqlite`、`mysql` 或 `postgresql`。启用用户面门禁时必填 |
| `GATEWAY_MANAGER_DB_HOST`、`GATEWAY_MANAGER_DB_PORT`、`GATEWAY_MANAGER_DB_USER`、`GATEWAY_MANAGER_DB_PASSWORD`、`GATEWAY_MANAGER_DB_NAME` | 空 | Manager 库的连接信息，使用只读账号 |
| `GATEWAY_MANAGER_PG_SCHEMA` | `public` | PostgreSQL 的 schema |
| `GATEWAY_MANAGER_DB_SQLITE_PATH` | 空 | 类型为 `sqlite` 时的数据库文件路径 |
| `GATEWAY_MANAGER_DB_QUERY_TIMEOUT` | 5 | 单次查询的超时，单位秒 |

没有功能开关。是否启用由 D-01 的判定决定，随版本生效。

### 5.5 数据模型与事实归属

| 数据 | 语义与隔离范围 | 权威位置 | 创建、更新与释放 |
|---|---|---|---|
| 平台会话凭据 | 浏览器持有的访问令牌 | 身份中心签发；请求的 `Authorization` 头或 cookie `openjiuwen_user_access_token` 携带 | Gateway 只在处理请求时读取，不落盘。WS 连接上保存在连接对象里，随连接结束释放 |
| 用户与组织 | 当前用户及其组织 | 身份库 | 每次认证由身份中心返回，Gateway 不缓存 |
| 实例授权 | 哪些用户或组织可以使用本实例 | Manager 管理库 | Manager 维护，Gateway 每次判定时查询 |
| 本实例标识 | 这个 Gateway 所属的实例 | Gateway 库的 `cluster_identity` 表 | Manager 的全量同步写入，Gateway 按现有的 30 秒缓存读取 |

### 5.6 正常执行流程

HTTP 请求：

1. `dispatch_http_request` 判断是否启用用户面门禁。未启用时走原有路径。
2. 从请求头或 cookie 取凭据，调身份中心校验会话。
3. 收集请求头、query 和请求正文里对三个身份字段的声明值，检查是否互相冲突。
4. 核对声明的 `user_id` 与认证出的用户是否一致，声明的 `group_id` 是否属于用户的组织。
5. 按路径判断是否必须带 `bot_id`。
6. 查询实例授权并判定。
7. 通过后，用认证出的用户和声明的作用域构造身份，继续原有的处理流程。

WS 握手的步骤相同，声明值只来自请求头和 query。WS 上行消息的复核见 5.9。

### 5.7 异常、中断与重试处理

- 没有凭据或会话无效：拒绝，HTTP 返回 401；身份中心返回 403 时返回 403。不调用实例准入。
- 声明冲突或不一致：拒绝，返回 403。
- 没有实例授权：拒绝，返回 403。
- 身份中心不可用：HTTP 和 WS 握手返回 503；WS 上行复核时关闭连接。不重试，与 user-backend 现在的做法一致。
- Manager 库不可用、查询超时、没有读到本实例标识：同上，按不可用处理。
- 被拒绝的请求不产生任何业务副作用：门禁位于身份解析之前，此时还没有创建出站对象之外的状态。

### 5.8 安全与授权边界

- 可信身份的唯一来源是身份中心的响应。客户端声明的 `X-User-Id` 只用于对账，不再作为身份来源。
- 凭据可能出现在 `Authorization` 头、cookie 和 query 中。日志只记录认证结果和错误码，不记录请求头、query 和正文。
- 撤销授权在下次请求或下一条上行消息生效，因为每次判定都重新查询。
- 实例准入确认的是“用户获准使用本实例”。会话归属仍由 AgentServer 校验。

### 5.9 并发与一致性

WS 连接上每条上行消息都会触发一次身份中心调用和一次授权查询，与 user-backend 现在的做法一致。同一连接上多条消息同时到达时会并发发起多次调用。实现可以让同时到达的消息共用一次校验，但不在时间上做缓存，否则撤销授权不能在下一条消息生效。握手时确定的 `group_id` 和 `bot_id` 在连接期间不变。

## 6. 影响面与实施设计

### 6.1 修改点与实施顺序

| 实施项 | 模块 / 文件或符号 | 修改内容与责任 | 必要前置 / 独立验证产物 |
| --- | --- | --- | --- |
| I-01 | `enterprise/user_plane_auth/settings.py`、`identity_center.py`、`platform_session_authenticator.py` | 认证器及其配置，不接入 | 身份中心每种响应的用例 |
| I-02 | `enterprise/user_plane_auth/reconciliation.py`、`grants.py`、`instance_admission.py` | 对账、数据来源和准入判定，不接入 | 固定输入的判定用例；读真实视图的查询用例 |
| I-03 | `enterprise/user_plane_auth/user_plane_gate.py`、`enabled.py`；`channel_manager/web/web_http_dispatch.py`；文件接口中间件；`web_channel_app.py`；`ws_connection_adapter.py`；`web_connect.py` | 组合门禁，并接入 HTTP 入口和 WS 握手 | 每种结论在两种入口上的用例 |
| I-04 | `channel_manager/web/web_connect.py` 的 `_handle_raw_message` | WS 上行消息复核 | 会话撤销、授权撤销、依赖不可用的用例 |
| I-05 | `extensions/runtime_management_extension/agent_authorization.py`；连接身份到请求元数据的传递 | Agent 准入增加组织归属校验 | 组织属于与不属于用户的用例 |
| I-06 | `docs/zh/`、`docs/en/` | 新增配置的说明 | 文档与配置一致 |

接入 HTTP 入口时需要逐一核对 user-backend 转发范围内的入口：`api` 和 `gateway-api` 两类路径经过 `dispatch_http_request`；`file-api` 经过文件接口的中间件；`share-api` 需要在开发时确认其处理位置。Web 代理不在 user-backend 的转发范围内，不接入。

### 6.2 文档同步

- spec：新增 `specs/enterprise/S_01_user_plane_auth.md`，记录用户面门禁的判定顺序、错误码和配置。
- 架构 / 模块约定：无调整。
- 开发计划：工作区文档 agentos-auth-unification-phase2-impl.md。
- 其他入口：`docs/zh/` 与 `docs/en/` 中的配置说明。

## 7. 兼容与迁移

- 影响对象：企业版用户面的全部请求；新增两项必填配置。
- 处理策略：分两步上线。第一步上线本方案，此时 user-backend 仍在前面校验，对外的行为与现在相同，需要防范的是误拒。第二步在第一步稳定之后，让 user-backend 停止校验（另一个仓库的改动），本方案的行为差异随之生效。
- 必要步骤与失败处置：上线前逐个 Gateway 副本确认两项配置已经就绪，并且已经读到自己所属的实例。配置缺失时 Gateway 启动报错，不会带着不完整的配置运行。
- 回退边界：第一步可以回退 Gateway 的版本；第二步之后如果要回退 Gateway，必须先恢复 user-backend 的校验。

## 8. 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级与环境 |
| --- | --- | --- | --- | --- |
| D-20261205-1646-V-01 | 身份中心返回 200 | 用假的传输层调用认证器 | 身份来源为已验证，用户取响应值，组织列表完整 | 单测 |
| D-20261205-1646-V-02 | 没有凭据；身份中心返回 401、403、5xx、非 JSON、超时 | 同上 | 前两种为拒绝并带原状态码；其余抛出不可用异常 | 单测 |
| D-20261205-1646-V-03 | 凭据在请求头或在 cookie 中 | 同上 | 两种来源都能取到 | 单测 |
| D-20261205-1646-V-04 | 三个身份字段的声明值：未声明、一致、冲突、与认证结果不一致、组织不属于用户 | 调用对账函数 | 结论与 user-backend 的规则逐项相同 | 单测，固定输入 |
| D-20261205-1646-V-05 | 授权行：允许、拒绝优先、过期、禁用、没有匹配 | 调用判定函数 | 结论与 user-backend 的规则逐项相同 | 单测，固定输入 |
| D-20261205-1646-V-06 | 在临时数据库中建视图并写入授权行 | 调用 `ManagerDbGrantSource` | 返回的行与查询条件一致 | 单测，临时 SQLite |
| D-20261205-1646-V-07 | HTTP 入口和 WS 握手的每种结论 | 调用接入位置 | 状态码为 401、403、503，与第 5.7 节一致 | 单测 |
| D-20261205-1646-V-08 | 握手后会话被撤销；握手后实例授权被撤销；身份中心不可用 | 发送上行消息 | 消息不转发，连接以 1008 关闭；下行不受影响 | 单测 |
| D-20261205-1646-V-09 | AgentOS 场景；个人版 | 调用接入位置 | 不经过用户面门禁，行为与改动前相同 | 既有的对照用例 |
| D-20261205-1646-V-10 | Agent 准入：`group_id` 属于或不属于用户的组织 | 调用准入判定 | 属于时按原有规则判定；不属于时拒绝 | 单测 |

## 9. 设计风险与已知限制

### 9.1 设计风险

| 风险 / 触发条件 | 对本次方案的影响 | 已有应对措施 | 核实或验证方式 |
| --- | --- | --- | --- |
| 企业版用户面的 Gateway 并非以 runtime 模式运行 | 用户面门禁不会启用 | 判定集中在 `user_plane_enabled()` | 核对目标环境的部署配置 |
| Gateway 尚未读到自己所属的实例就开始处理请求 | 所有请求返回 503 | 按不可用处理，不放行 | 在环境中升级 Gateway 后确认 |
| 漏接 user-backend 转发范围内的某个 HTTP 入口 | 该入口的请求不经对账 | 第 6.1 节列出核对清单 | 逐个入口验证 |
| 每条上行消息一次在线调用和一次查询 | 时延增加 | 调用次数与 user-backend 现在相同 | 上线前实测 |

### 9.2 已知设计限制

- Gateway 的实例准入依赖 Manager 库在线。
- 被拒绝时响应正文的格式与 user-backend 不同，状态码相同。
- 第 5.9 节的并发调用没有做合并。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-05 | yechenzhen | 方案整体、决定记录第 1 到 10 项 | 确认按此实施 | 用户在工作会话中先确认二期实现计划的全部事项，随后确认实例授权先直接读 Manager 库视图；设计记录据此编写 |
| 2026-12-05 | 待用户确认（开发阶段提出） | 实现位置的调整 | 待确认 | 开发时发现两处需要调整，已按调整后的方案实现，等待用户确认：WS 握手的检查移到握手被接受之前（D-04）；用户面场景改为按“企业版且 runtime 模式”判定（D-01） |
| 2026-12-09 | yechenzhen | 无组织用户的组织归属 | 确认按 user-backend 的规则修正 | 二期实现把 `__none__` 过滤后，没有为无组织用户保留占位组织，这类用户声明 `group_id=__none__` 时被拒绝。用户确认修复；修复记录见 bugfix `B_20261209_1710_user-plane-no-organization-admission` |

## 11. 参考与交接

- 关联设计、架构和 spec：`specs/enterprise/S_01_user_plane_auth.md`（随本方案新增）。
- 开发交接：已确认范围见第 2.3 节；关键决策见第 4.2 节；待决问题见第 3 章；验证的通过条件见第 8 章。
- 关联实施归档：尚无。
