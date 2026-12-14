---
id: S_02_fd_pressure_governance
title: AgentOS 文件描述符容量预算与压力保护规约
type: S
author: null
author_email: null
modules: [common, application, channel_manager, routing, southbound/orchestration, extensions/agentos]
files:
  - agent_gateway/common/fd_limits.py
  - agent_gateway/app_gateway.py
  - agent_gateway/application/single.py
  - agent_gateway/channel_manager/base.py
  - agent_gateway/channel_manager/channel_manager.py
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py
  - agent_gateway/channel_manager/web/web_channel_app.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/extensions/agentos/agentos_router/agentos_authenticator.py
  - agent_gateway/extensions/agentos/agentos_router/ssh_relay.py
  - agent_gateway/routing/base_ws_channel.py
  - agent_gateway/routing/protocol_runtime.py
  - agent_gateway/southbound/orchestration/managed/router.py
---

# AgentOS 文件描述符容量预算与压力保护规约

最近一次修订：2026-12-15。关联设计：[D-20261215-0034-agentos-fd-pressure-governance](../../designs/active/D-20261215-0034-agentos-fd-pressure-governance/design.md)，关联实施记录：[F_20261215_0115_agentos-fd-pressure-governance](../../features/F_20261215_0115_agentos-fd-pressure-governance.md)。

- **有界 `RLIMIT_NOFILE` 软上限**：仅在 `JIUWENSWARM_RUNTIME_PROFILE=agentos` 下，Gateway 启动期将 `RLIMIT_NOFILE` 软上限抬升至 `min(hard_ceiling, target_cap)`。默认 `target_cap = 65536`，可通过 `AGENT_GATEWAY_NOFILE_LIMIT`（兼容 `AGENTOS_NOFILE_LIMIT`）覆盖为正整数；非法或非正取值忽略并告警。`hard == RLIM_INFINITY` 时以 `/proc/sys/fs/nr_open`（不可读时回退 `65536`）作为硬上限天花板。若继承的 `soft` 已不低于 `target_cap`，保持原 `soft` 不降低。非 `agentos` 形态不触发启动期软上限修改与后台周期巡检。
- **双水线迟滞与 `EMFILE`/`ENFILE` 即时熔断**：进程级 `FdPressureController` 维护两档压力状态：
  - `used / soft > 0.80` 进入高压（`elevated=True`），输出包含 `/proc/self/fd` 目标类型分布（`socket`、`pipe`、`anon_inode:<detail>`、`device`、`file`、`other`）的告警快照；
  - `used / soft > 0.90` 进入临界准入保护（`critical=True`）；
  - 任一入口或南向调用捕获异常链（含 `__cause__`、`__context__`、`os_error`、`args`）中的 `errno.EMFILE` / `errno.ENFILE` 时，`record_fd_exhaustion()` 立即激活 `elevated=True, critical=True` 并维持 `15s` 冷却窗口；
  - 冷却窗口结束且实测 `used / soft <= 0.70` 后同时解除 `elevated` 与 `critical`。`FdPressureMonitor` 在 `run_single` 启动时立即采样一次，之后每 `30s` 通过 `asyncio.to_thread` 采样一次。
- **北向准入降载**：当 `is_agentos_runtime()` 且 `critical` 激活时，北向新建流量快速拒绝以保护存量会话：
  - `WebChannel` HTTP 中间件对除 `/health`、`/api/v1/health` 外的请求返回 `503 Service Unavailable` 与 `Retry-After: 5`；请求执行抛出 `EMFILE`/`ENFILE` 时同样触发即时熔断并返回 `503`；
  - `WebChannel` 与应用插件 WebSocket 建连入口以关闭码 `1013`（`server busy: fd pressure`）拒绝；
  - `WebProxy` 新建 HTTP 返回 `503`（`Retry-After: 5`），新建 WebSocket 以 `1013` 关闭；转发期间遇到 `EMFILE`/`ENFILE` 同步触发熔断并以 `503`/`1013` 返回；
  - `ProtocolRuntime`（TUI/ACP）握手入口返回 HTTP `503`（`Retry-After: 5`）。
- **连接计数与破坏性沙箱清理分离**：
  - `ChannelEvent`、`ChannelManager.report_channel_event` 与 `BaseWsChannel.report_disconnect` 提供向后兼容的可选关键字 `reason: str = ""` 与 `resource_pressure: bool = False`（自定义三参 reporter 自动回退）；
  - `WebChannel` 与 `ProtocolRuntime` 断连时若断连异常为 `EMFILE`/`ENFILE` 或当前 `elevated` 激活，上报 `reason="fd_pressure", resource_pressure=True`；
  - `ManagedRouter._on_channel_event("disconnected")` 始终递减 `user_connections` 以保持在线连接数准确，但在 `event.resource_pressure` 或 `is_fd_pressure_active()` 为真时不调度 `_delayed_cleanup`；`_delayed_cleanup` 唤醒执行及离线 `_handle_agent_ws_closed` 同样在 `is_fd_pressure_active()` 为真时跳过沙箱删除；
  - 南向 WS/SSH 建连重试判定、请求网络错误判定（`_is_agent_network_error`）及实例探活失败清理（`_cleanup_agent_on_instance_unavailable`）遇到 `EMFILE`/`ENFILE` 时触发即时熔断且不将其视为远端实例故障，不执行强制删沙箱；
  - `elevated` 激活期间跳过后台非必需的 `connect_warmup` 与 `pre_reconnect`。
- **连接与句柄收口不变量（全形态生效）**：
  - `WebProxy._proxy_ws` 在上游 `ws_ctx.__aenter__()` 成功后，将客户端 `websocket.accept()` 纳入 `try ... finally: await ws_ctx.__aexit__(...)` 保护范围，确保客户端握手提前断开时上游连接与 runtime hold 均成对释放；
  - `AgentOSAuthenticator` 为 IAM `httpx.AsyncClient` 配置有界连接池（`max_connections=64, max_keepalive_connections=16`），遇到本地 `EMFILE`/`ENFILE` 时快速失败不重试，并提供 `aclose()` 供 `ManagedRouter.shutdown()` 关闭连接池。
