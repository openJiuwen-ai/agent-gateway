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
  - tests/unit_tests/channel/test_web_channel_dual_protocol.py
  - tests/unit_tests/gateway/test_expert_upload_guard.py
  - tests/unit_tests/gateway/test_inbound_identity_projection.py
  - tests/unit_tests/gateway/test_issue_5448_zombie_stream_terminal_frame.py
  - tests/unit_tests/gateway/test_multimodal_write_policy.py
  - tests/unit_tests/gateway/test_skill_upload_gate.py
  - tests/unit_tests/gateway/test_web_http_agent_identity.py
  - tests/unit_tests/gateway/test_web_http_user_plane.py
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
