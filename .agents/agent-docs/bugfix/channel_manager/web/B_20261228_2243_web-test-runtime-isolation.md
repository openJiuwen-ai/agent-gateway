---
id: B_20261228_2243_web-test-runtime-isolation
title: 原生 Web 单测意外启动扩展与本机 CLI，影响 ping 与后续 WSS 停机
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - tests/unit_tests/conftest.py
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
  - tests/unit_tests/gateway/test_expert_upload_guard.py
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
