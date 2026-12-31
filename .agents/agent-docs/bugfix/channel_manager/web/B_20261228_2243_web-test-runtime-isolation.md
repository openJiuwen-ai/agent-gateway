---
id: B_20261228_2243_web-test-runtime-isolation
title: 原生 Web 单测意外启动扩展与本机 CLI，影响 ping 与后续 WSS 停机
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - tests/auth/test_enterprise_identity_characterization.py
  - tests/conftest.py
  - tests/integration/gateway/test_listener_tls.py
  - tests/unit_tests/channel/test_asset_publish_auth.py
  - tests/unit_tests/channel/test_web_a4p_identity.py
  - tests/unit_tests/channel/test_web_channel_dual_protocol.py
  - tests/unit_tests/channel/test_web_channel_mode_type_validation.py
  - tests/unit_tests/channel/test_web_channel_symphony_status.py
  - tests/unit_tests/channel/test_web_channel_user_id.py
  - tests/unit_tests/channel/test_web_channel_ws_sessions.py
  - tests/unit_tests/channel/test_web_handshake_user_plane.py
  - tests/unit_tests/channel/test_web_revocation_gate.py
  - tests/unit_tests/extensions/test_agentos_handshake_identity.py
  - tests/unit_tests/extensions/test_agentos_workspace_chat_auth.py
  - tests/unit_tests/gateway/test_credential_network_contract.py
  - tests/unit_tests/gateway/test_e2a_proxy.py
  - tests/unit_tests/gateway/test_expert_upload_guard.py
  - tests/unit_tests/gateway/test_gateway_listener_lifecycle.py
  - tests/unit_tests/gateway/test_inbound_identity_projection.py
  - tests/unit_tests/gateway/test_issue_5448_zombie_stream_terminal_frame.py
  - tests/unit_tests/gateway/test_multimodal_write_policy.py
  - tests/unit_tests/gateway/test_skill_upload_gate.py
  - tests/unit_tests/gateway/test_web_http_agent_identity.py
  - tests/unit_tests/gateway/test_web_http_user_plane.py
  - tests/unit_tests/gateway/test_web_mode_forwarding.py
  - tests/unit_tests/gateway/test_web_req_method_routing.py
  - tests/unit_tests/gateway/test_web_trace.py
  - tests/unit_tests/test_web_http.py
designs: []
design_note: 测试夹具限定原生协议场景，不改变通道启动或请求排空策略。
---

# 直接连接单测意外启动扩展与本机 CLI

## 现象与定位

`_QueueWebSocket` 返回一条请求即结束迭代，`WebChannel` 限时 5 秒等待在途处理器。首次 ping
经 `ensure_extensions` 触发进程级扩展装配，跟踪到 Core 事件总线注册内置处理器时导入检索组件。
冷启动时有过 `no ping response in []`，同一进程再次调用正常。即使通过，单独运行整份测试后
仍发现全局装配和本机 CLI；测试未运行与之配对的通道启停。不能用延长 ping 轮询来解决资源归属。
本次按[测试隔离决策](../../../features/F_20261228_2243_web-test-runtime-isolation.md)修正，不推断生产握手超时。

## 验证

- Windows / Python 3.14.0，`0165fd471`。分进程通过 `pytest.main` 运行
  `tests/unit_tests/channel/test_web_channel_dual_protocol.py`，两侧 16 通过；返回后基线的装配和 CLI
  均非空，候选均为空。预置装配哨兵并监测 `_build_assembly`，候选 16 通过，构建 0 次，原对象和
  配置加载函数均恢复。
- `pytest --no-cov -q -o log_cli=false`，上述文件与 `tests/unit_tests/gateway/extensions_v2/` 下
  `test_gateway_{transport_events,auth_points,request,extension_runtime_lifecycle}.py` 合跑 95 通过。
  另按顺序运行 `tests/unit_tests/` 下 `gateway/test_git_diff_watcher_{cleanup,files}.py`、
  `gateway/test_diff_watch_session_id_propagation.py`、双协议、`gateway/test_application_assembly_contract.py`、
  `gateway/test_e2a_proxy.py`、`gateway/test_app_web_handlers.py`，基线曾 490 通过、仅普通 ping 失败，
  候选 491 通过。两组有重叠，依赖守卫无新增命中。
- 未跑全仓或真实外部 AgentServer；若装配单例或配置读取入口变化，需复核测试前后的资源状态。

## 2026-12-29：HTTP 分发遗留的 CLI 跨事件循环关闭

Windows / Python 3.14.0，`306231b8a`，agent-core `386ec418`。在同一进程用
`python -m pytest --no-cov -q -o log_cli=false` 依次执行：

1. `tests/unit_tests/gateway/test_web_http_agent_identity.py::test_http_dispatch_injects_agent_identity`
2. `tests/integration/gateway/test_listener_tls.py::test_web_listener_enforces_handshake_auth_over_wss`

前者只注销请求出站，`dispatch_http_request` 经 `intercept_gateway_http`、`start_extensions`
发布的装配与本机 CLI 仍在。其 `asyncio.run` 退出后，后者复用了旧宿主，握手后在
`channel.stop()` 关闭旧循环上的 CLI 时触发 `AttributeError: 'NoneType' object has no attribute '_stop_serving'`。
不在停机时吞异常，也不让后续用例负责关闭前一用例的服务。

- 复用原生传输夹具后，最小顺序回归由 1 通过、1 失败变为 2 通过。
- `pytest.main` 预置装配与 CLI 哨兵，监测 `_build_assembly`。显式选择该夹具的 70 项通过，
  构建 0 次，每项结束后原装配、CLI 和配置函数均已恢复。
- 变更的测试模块、`gateway/test_web_http_*.py`、`gateway/extensions_v2/test_gateway_{transport_events,auth_points,request,extension_runtime_lifecycle}.py`
  与 `tests/integration/gateway/test_{listener_tls,extension_cli_lifecycle}.py` 同进程运行，611 通过，
  1 项因缺少 wave 4 gateway ops 跳过。集合有重叠，未跑全仓或外部 AgentServer。

## 2026-12-29：吊销测试遗留的 CLI 影响后续 WSS 停机

Windows / Python 3.14.0，基线 `69a7830fe`。以 `python -m pytest --no-cov -q -o log_cli=false`
依次运行以下两项，后者在 `channel.stop()` 中关闭前一个事件循环上的 CLI 服务，
触发 `AttributeError: 'NoneType' object has no attribute '_stop_serving'`。单跑 TLS 文件 11 项通过。

1. `tests/unit_tests/channel/test_web_revocation_gate.py::test_no_gate_leaves_the_handshake_untouched`
2. `tests/integration/gateway/test_listener_tls.py::test_web_listener_enforces_handshake_auth_over_wss`

吊销文件独立执行前后经 `pytest.main` 检查：13 项均通过，但原来从空变为留有装配与 CLI；
复用隔离后两者均为空。预置两个哨兵后合跑双协议与吊销测试，30 项通过，宿主构造 0 次，
两对象及配置函数均恢复。未修改真实 CLI 的关闭行为。

- 最小复现两项通过。四份 `test_web_proxy_*.py`、吊销、`test_web_proxy_router_startup.py`
  和 `test_listener_tls.py` 同进程顺序回归从 138 通过、1 失败变为 139 通过。
- 两组原生测试与前述四份扩展测试合跑 114 项通过。上述集合有重叠，未做全仓或外部服务联调。

## 2026-12-30：直接派发与握手的其他入口

Windows / Python 3.14.0，agent-core `386ec418`、security-mask `40cc6de2`，基线 `264a534c2`。
以相同 pytest 参数先运行 `tests/unit_tests/gateway/test_web_trace.py::test_distinct_roots_and_scope_restored`，
再运行上述 WSS 握手，基线 1 通过、1 失败，修复后 2 通过。追踪首个 `_build_assembly` 调用：
`_handle_raw_message` 经 `_handle_request_message`、`ensure_extensions` 启动宿主，测试只关了追踪
provider。单跑 `test_agentos_workspace_chat_auth.py` 两条 Web 握手也都通过，但装配和 CLI 均残留。

- 顺序运行 `tests/unit_tests/` 下 `channel/test_web_{a4p_identity,channel_mode_type_validation,channel_symphony_status,channel_user_id,channel_ws_sessions,handshake_user_plane,revocation_gate}.py`、
  `extensions/test_agentos_{handshake_identity,workspace_chat_auth}.py`、`gateway/test_web_{mode_forwarding,req_method_routing,trace}.py`
  和上述 TLS 文件，基线 317 通过、1 失败，候选 318 通过。
- 在同一批单测中按夹具选出 152 项，`pytest.main` 预置装配与 CLI 哨兵并统计真实构建。
  152 项通过，构建 0 次，每次结束原装配、CLI 和配置函数均恢复。未跑全仓，未连接外部 IAM 或 AgentServer。

## 2026-12-31：监听器单测也会接管其他事件循环的宿主

Windows，Python 3.11.18、3.14.0，基线 `8b1b408d1`。新进程单跑
`tests/unit_tests/gateway/test_gateway_listener_lifecycle.py::test_web_start_waits_until_stop_and_preserves_connection_cleanup`，
两版均出现过 `wait_ready()` 在 5 秒处超时。启动时后台 `ensure_extensions` 与监听器共用事件循环，
端口就绪和扩展装配完成是两个不同的条件。另在隔离进程先通过 `WebChannel.start_extensions()`
启动真实宿主与本机 CLI，关闭原循环后再运行此用例，两版均在 `channel.stop()` 关闭旧 CLI 时
报 `_stop_serving` 的 `AttributeError`。延长等待不能解决跨循环关闭。不能据此断定历史上每次抖动都来自同一原因。

首版隔离四项单测、集成测试显式等待扩展时：

- 两版单跑均通过。重复上述旧循环场景，四个启停用例各版均通过，宿主构建 0 次；逐项确认原装配与
  CLI 引用恢复。3.14 保留旧循环时也验证了原 CLI 仍在监听，最后由原循环正常关闭。
- 3.11 禁用扩展且让服务端丢弃一次 Pong，原用例只等待 Ping 写出，仍通过；改后在 `await pong`
  超时。3.14 把服务端关闭码改成 1011，仍在客户端的 1001 断言处失败。两项仅为独立反例。
- 仅隔离单测后，顺序运行上述监听器文件、`tests/integration/gateway/test_listener_tls.py`、
  `test_extension_cli_lifecycle.py`，两版均 27 通过、WSS 鉴权首个握手超时。把扩展准备放回
  集成测试的启动阶段后各 28 通过。3.11 另观察到发起 WSS 连接前运行时与 CLI 已发布，原生
  鉴权拒绝、客户端收到 401，停机后两者均已释放。
- `python -m pytest --no-cov -q -o log_cli=false`：监听器、生命周期、双协议、扩展装配与鉴权、
  Runtime、登录和 AG-UI 共 11 份单测各版 323 项通过。含上述顺序回归去重后各 336 项。
  四个启停用例和六个历史失败节点按十种顺序混排，各版 100 次通过。未连接外部 AgentServer。

### 开启覆盖率时的 WSS 鉴权回归

首版在 Python 3.11 开启覆盖率合跑时出现 119 通过、1 失败：`ensure_extensions()` 等待后台
装配锁时触发 15 秒超时，尚未发起 WSS 握手。单跑通过。按[修订后的隔离决策](../../../features/F_20261228_2243_web-test-runtime-isolation.md)
将原生鉴权用例纳入显式隔离，不再依赖扩展冷启动。独立反例让通道直接返回拒绝结果而不调用
已注册的鉴权回调，客户端仍收到 401，但新断言因调用次数为零而失败。

- 两版分别重跑全部使用夹具的单测文件和相邻回归，均 1,039 项通过。带覆盖率顺序运行
  `test_gateway_listener_lifecycle.py`、`test_listener_tls.py`、`test_extension_cli_lifecycle.py`
  及 Runtime、登录、AG-UI 三份单测，各 120 项通过（与前组重叠 107 项）。十种顺序混排各 100 次通过。
- 预置另一循环的真实宿主和 CLI 后，四项单测及 WSS 鉴权均通过，无新宿主构建，原对象逐项恢复。
  此验证不衡量生产环境的扩展启动耗时，未连接外部 AgentServer。

## 2026-12-30：凭据握手与回放分别留下本机 CLI

Windows / Python 3.14.0，基线 `2616fd3d5`。在同一进程用 `python -m pytest --no-cov -q -o log_cli=false`
依次运行以下节点（前 3 个文件位于 `tests/unit_tests/gateway/`）：

1. `test_credential_network_contract.py::test_web_ws_and_http_use_explicit_credentials_over_real_as_network`
2. `test_enterprise_link_mtls.py::test_web_channel_keeps_http_and_websocket_without_mtls[personal-default]`
3. `test_e2a_proxy.py::test_chat_send_and_runtime_replay_use_same_web_application`（3 个参数）
4. `tests/integration/gateway/test_listener_tls.py::test_web_listener_enforces_handshake_auth_over_wss`

基线 4 通过、2 失败。第 1 项握手经 `start_extensions` 装配，但结束时只停止自建的 uvicorn
和消息派发等服务；第 3 项经 `ensure_extensions` 装配，注销 socket 不会停止宿主。
第 2、4 项分别在关闭前一轮 CLI 时触发 `_stop_serving` 属性错误。第 2 项未启用 mTLS，
因此该错误不依赖企业证书校验是否成功。

最初尝试两处都禁用扩展，关闭错误消失，但第 2 项成为首个装配宿主的测试，
在 Python 3.14 和 3.11 分别遇到过 `httpx.ConnectTimeout`。未据此增大超时。
凭据测试改为保留真实握手并在原循环关闭通道，只有直接送帧的回放测试复用原生传输夹具。

- Python 3.11.18 基线同样 4 通过、2 失败。修复后两个版本均 6 通过。
  `pytest.main` 在每个节点结束时观察装配、CLI 及其环境变量，6 项均无残留。
- Python 3.11.18 在握手后确认宿主与 CLI 已发布，再注入断言失败。观察到 uvicorn、通道、
  StubAgentServer 依次停止，原断言仍可见，装配、CLI 及其环境变量均已清空。
- 同版本合跑 A2A 频道与入站边界、凭据网络和流水线、本地凭据、E2A 代理、应用装配、
  Web 模式转发、企业 mTLS、扩展鉴权/请求/生命周期/传输事件及 TLS 和 CLI 集成测试，
  353 通过，1 项因缺少 wave 4 gateway ops 跳过。未接外部 AgentServer。

## 2026-12-31：凭据测试首次握手等待扩展冷启动

Windows / Python 3.11.18，在 `8b1b408d1` 上单跑 `test_credential_network_contract.py`，
保留 `--cov=agent_gateway`，可在 `connect()` 复现 `timed out during opening handshake`。
仅补充停机清理仍会失败：以客户端调用 `connect()` 为起点，0.033 秒进入
`start_extensions()`，12.527 秒才完成，已超过 `open_timeout=10`。3.14.0 同次对照
9.366 秒完成并通过，不能用一次通过排除时序问题。

改为在测试准备期间启动同一个宿主。上述 6 项顺序回归开启覆盖率后，两版均全部通过；
3.11 首次装配用了 13.075 秒，发起连接时装配已完成，握手再次调用同一入口直接返回。
逐项检查装配和 CLI 均已释放。3.11 在握手后注入断言，原断言可见，通道和本地服务仍被回收。
这些结果只验证测试时序和资源归属，不代表生产握手提速。

## 2026-12-31：企业 HTTP 身份测试影响后续凭据网络测试

`develop@fae11801c`，Windows / Python 3.14.0，同一进程依次运行：

1. `tests/auth/test_enterprise_identity_characterization.py::test_http_dispatch_identity_follows_the_trust_switch[full-remote-enterprise-trust_on]`
2. `tests/unit_tests/gateway/test_credential_network_contract.py`

第一项通过，第二项在建连前发现装配不为空。第一项的 `dispatch_http_request` 经
`intercept_gateway_http` 调用 `start_extensions()`，注销请求的 outbound 不会关闭进程级宿主。
只隔离负责原生身份投影的 36 个参数场景，保持第二项的入口、退出断言和真实扩展启动不变。

修复后上述两项通过。先跑 `tests/auth`，再跑网关的鉴权注入、凭据网络、定时任务绑定、
Harmony 运行时、本地凭据、登录模型、模型目录、会话绑定和 Web 鉴权路由 9 个文件，
Python 3.11.18 和 3.14.0 各 725 项通过。3.11 逐项检查结束状态，装配和本机 CLI 均无残留。
