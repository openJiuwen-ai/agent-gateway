---
id: D-20261215-0034-agentos-fd-pressure-governance
title: AgentOS Gateway 文件描述符容量预算与压力保护设计方案
slug: agentos-fd-pressure-governance
status: in-development
stage: active
approved-date: 2026-12-15
type: D
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-15
updated: 2026-12-15
domain: core
modules: [common, application, channel_manager, routing, southbound/orchestration, extensions/agentos]
tags: [agentos, fd-pressure, admission-control, lifecycle]
scope: AgentOS Gateway 进程文件描述符软上限预算、实时压力状态、北向准入降载、断连延迟清理保护与连接池收口
related: [D-20261204-1625-agentos-instance-admission]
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
  - tests/unit_tests/common/test_fd_limits.py
  - tests/unit_tests/gateway/test_fd_limit_wiring.py
  - tests/unit_tests/extensions/test_agentos_fd_pressure.py
---

# AgentOS Gateway 文件描述符容量预算与压力保护设计方案

## 背景、范围与装配事实

在 AgentOS 一体机部署（`JIUWENSWARM_RUNTIME_PROFILE=agentos`）中，systemd 默认以 `RLIMIT_NOFILE` `soft=1024 / hard=524288` 启动 Gateway。Gateway 同时持有北向客户端连接、南向每实例 WebSocket、IAM/Registry/ADX HTTP 连接池以及动态 WebProxy 连接，满载时极易触及 `1024` 软上限并抛出 `EMFILE`（`Errno 24`）或系统级 `ENFILE`（`Errno 23`）。

若仅在启动时把 `soft` 直接抬到 `hard=524288` 并做 `30s` 周期告警，仍存在三类缺口：

1. **上限无界掩盖泄漏**：`524288` 远超单节点实例与连接预算，一旦下游句柄或连接池泄漏，在触及进程内存/内核瓶颈前不会触发保护。
2. **故障级联误删沙箱**：发生 `EMFILE` 或 FD 高压时，北向 Web/TUI 连接异常断开触发 `ChannelEvent(event_type="disconnected")`；`ManagedRouter._on_channel_event` 将用户连接数减到 `0` 后无差别启动 `_delayed_cleanup`，把网关自身资源耗尽误判为“用户主动离线”，批量删除正在使用的内置沙箱。
3. **缺少即时熔断与连接收口**：`30s` 轮询无法拦截突发连接风暴；`WebProxy` 在 `ws_ctx.__aenter__()` 成功后若 `websocket.accept()` 抛错会遗漏 `__aexit__`；`AgentOSAuthenticator` 的 `httpx.AsyncClient` 未配置显式连接池上限且缺少 `aclose()`，导致 `ManagedRouter.shutdown()` 无法关闭该连接池。

```mermaid
flowchart LR
    A[app_gateway.main / run_single] --> B[common.fd_limits: 有界 NOFILE + FdPressureController]
    B --> C[Web / WebProxy / TUI 北向准入: HTTP 503 / WS 1013]
    B --> D[WebChannel / ProtocolRuntime 断连上报: resource_pressure]
    D --> E[ManagedRouter: 保持连接计数准确 + 抑制高压期 _delayed_cleanup + 跳过预热/预重连]
    F[WebProxy WS & AgentOSAuthenticator] --> G[成对释放上游 WS + 有界 httpx 连接池与 aclose]
```

本次覆盖 AgentOS 运行时下的有界 `RLIMIT_NOFILE` 抬升、FD 分类诊断、进程级 `FdPressureController`（含周期水线迟滞与 `EMFILE`/`ENFILE` 即时触发）、北向 HTTP/WS 准入降载、压力感知的断连延迟清理抑制，以及已核实的 `WebProxy` / `AgentOSAuthenticator` 连接收口。个人版与非 AgentOS 部署保持原有软上限与默认行为不变（连接收口修复对所有形态均安全生效）。

## 方案与取舍

### D-01 有界 `RLIMIT_NOFILE` 容量预算与 FD 类型盘点

- **选择与依据**：在 `agent_gateway/common/fd_limits.py` 中默认将 AgentOS 软上限抬升至 `min(hard_or_kernel_ceiling, target_cap)`，默认 `DEFAULT_NOFILE_TARGET = 65536`，支持通过环境变量 `AGENT_GATEWAY_NOFILE_LIMIT`（兼容 `AGENTOS_NOFILE_LIMIT`）显式覆盖目标上限；若继承的 `soft` 已经高于 `target_cap`（例如运维通过 systemd `LimitNOFILE=` 显式调大），则保留继承的 `soft` 不回退。告警时对 `/proc/self/fd` 执行有界 `readlink` 分类统计（`socket`、`pipe`、`anon_inode`、`file`、`other`），异步路径通过 `asyncio.to_thread()` 执行，不阻塞事件循环。
- **备选排除**：直接拉满 `hard=524288` 会使异常连接堆积失去合理边界，告警阈值（`80%` = 41.9 万 FD）在实际 OOM/内核耗尽前几乎不会触发，故不采用。

### D-02 双水线迟滞 + `EMFILE`/`ENFILE` 即时触发的压力控制器

- **选择与依据**：引入进程级 `FdPressureController`：
  - **告警水线（`warn_ratio=0.80`）与临界准入水线（`critical_ratio=0.90`）+ 恢复水线（`recovery_ratio=0.70`）**：高于 `0.80` 进入高压（抑制后台预热与预重连、打印分类快照），高于 `0.90` 进入临界准入保护（拒绝新建北向业务连接），回落到 `<= 0.70` 后解除状态，防止阈值附近抖动。
  - **`EMFILE`/`ENFILE` 即时触发器**：提供 `is_fd_exhaustion_error(exc)` 递归检查异常链（`__cause__` / `__context__`）中的 `errno.EMFILE` / `errno.ENFILE`；一旦任一入口或南向连接捕获该错误，调用 `record_fd_exhaustion(exc, source=...)` 立即激活临界压力并维持短暂冷却窗口（默认 `15s`），无需等待 `30s` 巡检周期，冷却窗口结束后经水线复检恢复。

### D-03 北向准入保护与后台重操作降载

- **选择与依据**：当 `is_agentos_runtime()` 且临界 FD 压力激活时：
  - `WebChannel` HTTP 中间件对非探活路径（放行 `/health`、`/api/v1/health`）直接返回 `503 Service Unavailable`（携带 `Retry-After: 5`）；新建 WebSocket 在握手/建连入口以 `1013`（Try Again Later）或 HTTP `503` 快速拒绝。
  - `WebProxy` 新建 HTTP 返回 `503`（`Retry-After: 5`），新建 WS 以 `1013` 关闭；`ProtocolRuntime`（TUI/ACP）握手入口返回 `503 Service Unavailable`（`Retry-After: 5`）。
  - `ManagedRouter` 在高压期跳过非必需的后台 `_schedule_connect_warmup` / `_warmup_user_agent_impl` 与 `_schedule_pre_reconnect` / `_pre_reconnect_impl`，把剩余 FD 留给存量会话与恢复流程。

### D-04 压力感知断连事件与沙箱误删防护

- **选择与依据**：保持 `ChannelEvent` 与 `BaseWsChannel.report_disconnect`、`ChannelManager.report_channel_event` 向后兼容，新增可选关键字字段 `reason: str = ""` 与 `resource_pressure: bool = False`。
  - `WebChannel` 与 `ProtocolRuntime` 在断连收尾时若检测到异常属于 `is_fd_exhaustion_error(exc)`（同步记录 `record_fd_exhaustion`）或当前 `is_fd_pressure_active()`，上报 `reason="fd_pressure"`、`resource_pressure=True`。
  - `ManagedRouter._on_channel_event` 在收到 `disconnected` 时**照常执行 `decrement_user_connections(user_id)`**，保证在线连接计数不漂移；但当 `event.resource_pressure` 为真或当前 FD 压力激活时，**不调度 `_delayed_cleanup`**。同时在 `_delayed_cleanup` 唤醒执行及 `_handle_agent_ws_closed` 离线分支中再次核对 `is_fd_pressure_active()`，若处于压力期则跳过立即删沙箱并记录 `"fd_pressure"`，交由压力恢复后的常规 `600s` idle reaper 兜底回收真正长期离线的沙箱。
- **备选排除**：不递减 `user_connections` 虽然也能阻止清理，但会导致用户真实离线后计数永久大于 `0`，造成沙箱永不回收；因此必须分离“连接计数记账”与“破坏性延迟清理决策”。

### D-05 已核实的句柄与连接池收口

- `web_proxy_listen.py::_proxy_ws`：将 `await websocket.accept()` 移入 `ws_ctx.__aenter__()` 成功后的 `try ... finally: await ws_ctx.__aexit__(...)` 保护块内，消除客户端提前断开时的上游 WS 泄漏。
- `AgentOSAuthenticator`：为 `self._auth_client` 显式配置有界 `httpx.Limits(max_connections=64, max_keepalive_connections=16)` 并补充 `async def aclose(self) -> None`，使 `ManagedRouter.shutdown()` 中已有的 `getattr(auth_client, "aclose", None)` 真正生效；同时在 IAM 请求遇到 `EMFILE`/`ENFILE` 时触发 `record_fd_exhaustion`。

## 验收与开发交接

| 验证 ID | 场景 | 测试边界与通过条件 |
| --- | --- | --- |
| V-01 | 有界 `RLIMIT_NOFILE` 与环境变量覆盖 | `soft=1024, hard=524288` 时默认抬升到 `65536`；设置 `AGENT_GATEWAY_NOFILE_LIMIT` 时按配置上限抬升（不超过 `hard`）；继承 `soft=131072 > 65536` 时保留 `131072` 不回退；非 `agentos` profile 不触发抬升与后台巡检 |
| V-02 | FD 分类统计、迟滞水线与 `EMFILE` 即时熔断 | `/proc/self/fd` 软链目标可聚合为 `socket/pipe/anon_inode/file/other`；跨过 `80%` 告警一次、跨过 `90%` 进入临界拒绝、回落 `<=70%` 恢复；注入 `OSError(errno.EMFILE)` 立即激活临界压力并在冷却与低水线复检后恢复 |
| V-03 | 北向准入降载 | AgentOS 临界 FD 压力激活时，Web HTTP 非探活路由与 WebProxy HTTP 返回 `503` + `Retry-After`，`/api/v1/health` 仍返回 `200`，Web / WebProxy WS 以 `1013`（或握手 `503`）快速拒绝，TUI 握手返回 `503` |
| V-04 | `EMFILE` 断连不误删沙箱但连接计数准确 | `WebChannel` 因 `OSError(errno.EMFILE)` 断开时上报 `ChannelEvent(resource_pressure=True, reason="fd_pressure")`；`ManagedRouter` 连接计数正常归零，但不调度/不执行 `_delayed_cleanup` 删除用户沙箱；高压期跳过 `connect_warmup` 与 `pre_reconnect` |
| V-05 | 连接收口回归 | `WebProxy` 在上游 `ws_ctx.__aenter__()` 成功后若 `websocket.accept()` 抛错，上游 `__aexit__` 必定执行；`ManagedRouter.shutdown()` 调用 `AgentOSAuthenticator.aclose()` 关闭底层 `httpx.AsyncClient` |

## 日期评审与修订

| 日期 | 评审人 / 确认方 | 评审或修订主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-15 | 用户（当前会话） | PR !885 根因检视与改进方案范围（流程 A + 方案1 全闭环治理） | 批准采用 A + 方案1 并进入实现与 PR 提交 | 确认包含有界 NOFILE 预算、实时 FD 压力状态与北向准入降载、压力感知断连沙箱保护、FD 分类诊断及连接池收口五项闭环能力 |

## 参考与交接

- 关联 Issue / PR：`#418`、参考未合入草案 `!885`。
- 关联设计：`D-20261204-1625-agentos-instance-admission`。
- 关联 spec：开发阶段新增 `.agents/agent-docs/specs/agentos/S_02_fd_pressure_governance.md`。
- 关联实施归档：开发阶段归档至 `.agents/agent-docs/features/`。
