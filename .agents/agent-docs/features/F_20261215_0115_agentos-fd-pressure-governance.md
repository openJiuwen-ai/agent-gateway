---
id: F_20261215_0115_agentos-fd-pressure-governance
title: AgentOS Gateway 文件描述符容量预算与压力保护闭环实施归档
type: F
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
  - docs/zh/reference/cli-and-environment.md
  - docs/en/reference/cli-and-environment.md
  - tests/unit_tests/common/test_fd_limits.py
  - tests/unit_tests/gateway/test_fd_limit_wiring.py
  - tests/unit_tests/extensions/test_agentos_fd_pressure.py
designs: [D-20261215-0034-agentos-fd-pressure-governance]
---

# AgentOS Gateway 文件描述符容量预算与压力保护闭环实施归档

## 关联依据

- 设计：[D-20261215-0034-agentos-fd-pressure-governance](../designs/active/D-20261215-0034-agentos-fd-pressure-governance/design.md)。
- spec：[S_02_fd_pressure_governance](../specs/agentos/S_02_fd_pressure_governance.md)。
- 日期：2026-12-15。
- 实际实施范围：针对 Issue `#418` 与未合入草案 PR `!885` 的局限，落地有界 `RLIMIT_NOFILE` 软上限（默认 `65536`，支持环境变量覆盖与高继承值保留）、`/proc/self/fd` 类型分类诊断、双水线迟滞 + `EMFILE`/`ENFILE` 即时熔断的 `FdPressureController`、北向 Web/WebProxy/TUI 准入降载（豁免健康探针）、压力感知断连与南向错误隔离（防止网关自身 `EMFILE` 级联误删用户沙箱）、以及 `WebProxy` 上游 WS 泄漏与 `AgentOSAuthenticator` 连接池收口修复。

## 决策归属与关系

在 `D-20261204-1625-agentos-instance-admission`（逻辑 Agent 实例数配额准入）基础上，补充进程级操作系统文件描述符维度的容量预算、准入降载与故障隔离。实例配额准入规约 `S_01_agentos-instance-admission` 保持不变。

## 上下文与跨边界影响

- 上游依赖版本（已核实）：`openjiuwen==0.1.22 @ 6b29a03ff3c2`、`openjiuwen-e2a==0.3.1 @ 908fe95eef6d`。
- 跨模块状态传播：
  - `agent_gateway/common/fd_limits.py` 持有进程内线程安全单例 `_DEFAULT_CONTROLLER`（`FdPressureController`）；
  - 产生方为 `FdPressureMonitor`（`asyncio.to_thread` 周期巡检）以及各北向/南向 I/O 边界捕获 `EMFILE`/`ENFILE` 时调用的 `record_fd_exhaustion()`；
  - 消费方包括北向 `web_channel_app.py`、`web_proxy_listen.py`、`protocol_runtime.py`（依据 `is_fd_admission_rejected()` 返回 HTTP `503` + `Retry-After: 5` 或 WS `1013`），断连上报方 `web_connect.py` 与 `protocol_runtime.py`（在 `ChannelEvent` 标记 `resource_pressure=True, reason="fd_pressure"`），以及南向 `ManagedRouter` 与 `ssh_relay.py`（跳过高压期预热/预重连，并在断连和南向本地 `EMFILE` 时禁止强制删除远端正常沙箱）。

## 实际实现与开发决策

1. **有界软上限而非直接拉满 `hard=524288`**：
   - `raise_nofile_soft_limit()` 默认以 `65536` 为目标上限，支持 `AGENT_GATEWAY_NOFILE_LIMIT`（优先）和 `AGENTOS_NOFILE_LIMIT` 覆盖；若运维已在 systemd unit 中显式配置更高 `soft`（如 `131072`），保留继承值不回退；`hard == RLIM_INFINITY` 时读取 `/proc/sys/fs/nr_open` 兜底。
2. **迟滞水线 + 即时 `EMFILE`/`ENFILE` 触发器结合**：
   - 仅靠 `30s` 轮询无法覆盖突发建连风暴；`is_fd_exhaustion_error(exc)` 遍历 `__cause__`、`__context__`、`os_error`（兼容 `aiohttp.ClientConnectorOSError`）与 `args`，一旦命中 `errno.EMFILE`/`ENFILE` 立即将控制器置入 `15s` 临界冷却期。
   - 告警日志在状态跨越 `80%` / `90%` 水线时单次打印 `/proc/self/fd` 软链分类摘要（`socket`、`pipe`、`anon_inode:<detail>`、`device`、`file`、`other`），回落至 `<= 70%` 时打印恢复日志，避免持续刷屏。
3. **彻底阻断“本地 FD 耗尽 -> 误判用户离线或沙箱损坏 -> 批量删沙箱”的级联故障**：
   - 北向断连：`ManagedRouter._on_channel_event("disconnected")` 照常执行 `decrement_user_connections(user_id)` 防止连接计数正漂移泄漏，但在 `event.resource_pressure` 或 `is_fd_pressure_active()` 下跳过 `_delayed_cleanup`。
   - 南向调用与探活：除设计列出的 `_on_channel_event`、`_delayed_cleanup`、`_handle_agent_ws_closed` 外，实施中核查南向错误路径后同步加固了 `_is_ws_connect_retryable`、`ssh_relay._is_ssh_connect_retryable`、`_is_agent_network_error` 以及 `_cleanup_agent_on_instance_unavailable`：当本地抛出或包装 `EMFILE`/`ENFILE`（例如 `wait_until_running` HTTP 探活失败通过 `AgentApiError.__cause__` 携带 `EMFILE`）时，触发 `record_fd_exhaustion` 且绝不调用 `_cleanup_agent_on_network_failure` 或强制删沙箱。
4. **真实句柄与连接池收口**：
   - `web_proxy_listen.py::_proxy_ws`：将 `await websocket.accept()` 移入 `ws_ctx.__aenter__()` 之后的 `try ... finally: await ws_ctx.__aexit__(None, None, None)` 块中，修复客户端在网关连上上游期间提前断开导致的上游 WS 泄漏。
   - `AgentOSAuthenticator`：显式设置 `httpx.Limits(max_connections=64, max_keepalive_connections=16)`，补充 `aclose()` 对接 `ManagedRouter.shutdown()`，并在 IAM 请求遇到 `EMFILE`/`ENFILE` 时快速失败免除无效的 3 次重试。

## 与设计的偏差

无目标方案偏差；实施中在 D-04 南向保护边界内补齐了 `ssh_relay._is_ssh_connect_retryable` 与 `ManagedRouter._cleanup_agent_on_instance_unavailable` 两条同样可能因本地 `EMFILE` 触发重试或误删沙箱的路径，已在 `S_02_fd_pressure_governance` 同步记录。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-15，V-01 ~ V-05 新增 FD 预算、分类、迟滞熔断、北向降载、沙箱保护与连接收口单测 | 分支 `fix/agentos-fd-pressure-governance`（基于 `3208ebb8c`），Windows Python 3.14.0（`openjiuwen==0.1.22 @ 6b29a03ff3c2`，`openjiuwen-e2a==0.3.1 @ 908fe95eef6d`） | `.venv/Scripts/python.exe -m pytest -q tests/unit_tests/common/test_fd_limits.py tests/unit_tests/gateway/test_fd_limit_wiring.py tests/unit_tests/extensions/test_agentos_fd_pressure.py` | 24 passed | 无（Linux 专属 `resource` 与 `/proc/self/fd` 行为通过受控桩在跨平台单测中覆盖真实分支） |
| 2026-12-15，关联通道、路由与协议运行时回归单测 | 同上 | `.venv/Scripts/python.exe -m pytest --no-cov -q tests/unit_tests/channel/test_web_proxy_channel.py tests/unit_tests/extensions/test_agentos_router.py tests/unit_tests/gateway/test_protocol_runtime_import_contract.py tests/unit_tests/extensions/test_agentos_ssh_relay.py tests/unit_tests/gateway/test_app_gateway_acp.py` | 413 passed | 无 |
| 2026-12-15，`jiuwenswarm` 反向依赖门禁扫描 | 同上 | `.venv/Scripts/python.exe scripts/check_no_jiuwenswarm_import.py` | 新增文件 0 命中（仓库既有基线仅 `workspace.py` 6 处） | 无 |

## 验证结论

- 已证明范围：`V-01` 至 `V-05` 全部验收条件（有界 `65536` 软上限及环境变量/高继承值处理、`/proc/self/fd` 分类、`0.80/0.90/0.70` 迟滞与 `15s` `EMFILE` 即时熔断、Web/WebProxy/TUI `503`/`1013` 准入降载及 `/api/v1/health` 豁免、`EMFILE` 断连及南向探活/请求异常不误删沙箱且连接计数归零、`WebProxy` WS 成对关闭与 `AgentOSAuthenticator` 连接池有界关闭）均已通过自动化单测验证，且既有 WebProxy、AgentOSRouter、SSH Relay、ACP/ProtocolRuntime 回归用例全部通过。
- 未覆盖或未通过的承诺：Linux 容器/systemd 宿主下的真实内核 `setrlimit` 与 `/proc/self/fd` 端到端压测由 Linux CI 与一体机环境承接。
- 可支持的交付判断：满足设计方案 `D-20261215-0034-agentos-fd-pressure-governance` 的全部交付与合入要求。

### 覆盖与资料同步

- 已新增规约 `.agents/agent-docs/specs/agentos/S_02_fd_pressure_governance.md`、实施归档本文档，并回填设计文档 `files:`。
- 已同步更新中英文环境变量参考文档 `docs/zh/reference/cli-and-environment.md` 与 `docs/en/reference/cli-and-environment.md`（补充 `AGENT_GATEWAY_NOFILE_LIMIT` 说明）。

## 已知遗留

无。
