# 传输边界事件与连接 Ops 实现

## 元信息

| 项 | 内容 |
| --- | --- |
| 类型 | feature |
| 编号 / slug | `F_18 / gateway-transport-events` |
| 关联计划 | Gateway Extensions V2：WebSocket 生命周期事件与 `ops.gateway` 扩容（PR 544） |
| 所属模块 | `agent_gateway/extensions_v2/{models,core_handlers/gateway_core,bootstrap,runtime,__init__,assembly}.py`、`agent_gateway/extensions_v2/handler_ops/gateway_ops.py`、`agent_gateway/channel_manager/web/{web_connect,ws_connection_adapter}.py` |
| 设计依据 | [S_12](../specs/S_12_gateway-transport-events-and-ops.md)、[S_01](../specs/S_01_gateway-extension-runtime.md)、[F_02](F_02_gateway-request-and-auth-gate.md)、[F_17](F_17_gateway-handshake.md) |
| 最近一次修订日期 | 2026-12-02 |
| 方案状态 | 已实现；定向用例 14 项通过，`extensions_v2` 回归 916 项通过，9 项失败为 Windows 符号链接权限的既有环境问题 |

## 1. 问题与目标

原有扩展点只覆盖 `gateway.handshake`、`gateway.request`、`gateway.disconnect`，传输边界本身不可观测、不可干预：
连接注册后无法拦截或下发欢迎信息，出站响应与入站原始帧没有策略点，流式增量不可改写，
重连不能拒绝或改绑，心跳不可观察；Ops 也只有 `gateway.request`，包无法查询或操作连接。

目标是在不改变原生行为的前提下补齐六个传输边界事件与连接级 Ops，并保证未安装相关包时零额外成本。

## 2. 范围与约束

### 2.1 本次范围

- 新增事件与数据类：`gateway.connect`、`gateway.response`、`gateway.frame`、`gateway.stream`、`gateway.reconnect`、`gateway.heartbeat`。
- 新增 CORE 默认处理器与统一注册，全部保持原生行为。
- 新增 `ops.gateway.connections / identity / send / close`。
- WebChannel 接入出站改写、原始帧过滤、流式改写、连接声明、重连改绑与心跳观察。
- 补全 `GatewayDisconnectInput` 的连接结束事实，以及 `GatewayRequestInput.connection_context`。

### 2.2 非目标

- 不替换或重做已合入的 `gateway.handshake` 握手流程。
- 不改变原生消息协议、会话绑定、心跳广播与清理顺序。
- 不提供跨用户管理能力；连接 Ops 不越过调用者身份边界。
- 不把 `gateway.response` 的 `replace` 定义成字段合并，它是整帧替换。

## 3. 总体方案与取舍

### 关键决策

**默认无意见。** 六个 CORE 处理器只校验输入类型并返回原生语义；未安装包不改变任何行为。

**热点短路。** `has_user_handler` 使没有 USER handler 的事件直接回原生路径，`frame`、`stream`、`response` 不进入总线。

**超时按路径分级。** 连接与重连预算 2 s；响应 50 ms、心跳 50 ms；流式 10 ms；原始帧 5 ms。
全部 fail open，超时只记日志，不阻断传输。

**连接声明只发一次。** 连接钩子与首帧懒装配共用 WeakSet；只有 `notify_gateway_connect` 真正下发后才标记，
这样启动竞态期间建立连接不会被误标记，后续首帧仍能补声明。

**流式 `replace` 局部覆盖。** `delta` 语义是增量字段，运行时以原 payload 为基底合并，
保留 `event_type`、`seq` 等结构字段；`stop` 继续以原 payload 合并 `final`。

**连接 Ops 以激活实例为权限根。** 调用者不是从可自述的 session metadata 推断，而是从发放 Ops 的激活记录
（`caller_for` + `current`）取得来源连接和身份；激活释放后旧 Ops 失效。
本人连接直接允许，跨连接要求两端都是握手校验身份且主体一致。

**未知连接不伪造身份。** `connection_identity` 对未知连接返回 `found=false`、`user_id=null`、`identity_source="none"`；
`send`/`close` 显式返回 `CONNECTION_NOT_FOUND`，不再先通过一个伪造的归属校验。

## 4. 实现要点

| 位置 | 改动 |
| --- | --- |
| `models.py` | 六个事件的 Input/Output；`GatewayDisconnectInput` 扩展连接结束字段；`GatewayRequestInput.connection_context` |
| `core_handlers/gateway_core.py` | 六个 CORE 处理器，统一保持原生行为 |
| `bootstrap.py` | `register_gateway_lifecycle_events` 注册默认处理器 |
| `runtime.py` | `connect/response/frame/stream/reconnect/heartbeat` 与超时常量；`connection_identity` 的 `found`/`identity_source`；关闭码与事件体积限制 |
| `__init__.py` | `apply_gateway_connect`、`intercept_gateway_response`、`filter_gateway_raw_frame`、`intercept_gateway_stream`、`intercept_gateway_reconnect`、`observe_gateway_heartbeat`；`notify_gateway_connect` 返回是否真正下发 |
| `assembly.py` | 连接钩子改注册 `announce_extensions_once`，与懒装配共用去重 |
| `web_connect.py` | 出站改写、原始帧过滤、流式改写、连接拒绝/欢迎、重连改绑、声明去重 |
| `ws_connection_adapter.py` | 暴露握手校验身份供身份来源判断 |
| `handler_ops/gateway_ops.py` | 四个连接 Ops 与统一授权、错误码 |

## 5. 检视意见处理

PR 544 的六条检视意见在本实现中全部处理，其中两条按更严格的语义实现：

| 意见 | 处理 |
| --- | --- |
| 首次业务帧重复声明 | 连接钩子与懒装配共用 `announce_extensions_once`；未激活不标记，下发成功才标记 |
| `stream replace` 丢失结构字段 | 改为以原 payload 为基底合并 `delta` |
| 连接 Ops 缺少入口测试 | 新增权限矩阵、release 回收、声明去重、帧结构四类用例 |
| 未知连接伪造调用者身份 | `found=false` + `CONNECTION_NOT_FOUND`，不再回退调用者 |
| 卸载后旧 Ops 仍可操作 | 按激活实例判定，不用同名包是否激活；旧 Ops 返回 `INACTIVE_PACKAGE` |
| 自述 `user_id` 用于跨连接授权 | 来源身份改为调用者连接；自述身份只能操作自身连接 |

## 6. 验证与遗留

已验证：

- `tests/unit_tests/gateway/extensions_v2/test_gateway_transport_events.py` 14 项通过。
- `tests/unit_tests/gateway/extensions_v2` 916 项通过；9 项失败均因 Windows 无符号链接权限（`WinError 1314`），与本改动无关。
- 覆盖本人/他人/同自述主体、未知连接、释放后旧 Ops、声明去重与 `replace` 帧结构。

遗留与限制：

- `StarletteWsAdapter.verified_claims` 目前没有调用方传入，身份可信度以 `verified_user_id` 为准；在 IAM 校验未开启的部署中，
  所有连接都是 `upstream-declared`，跨连接 Ops 会被拒绝。这是有意的保守行为，后续接线 claims 时再放开。
- 未做真实部署的越权攻击复现，也未跑基线对照；修复提交后需重新固定 SHA 并跑适用集成验证。
- 本次修改位于本地工作区，尚未提交或推送。
