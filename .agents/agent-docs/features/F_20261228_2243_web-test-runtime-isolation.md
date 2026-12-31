---
id: F_20261228_2243_web-test-runtime-isolation
title: Web 原生传输与请求分发单测隔离进程级扩展装配
type: F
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
design_note: 仅限定原生传输测试的运行环境，不改变生产路径或扩展契约。
---

# Web 原生传输与请求分发单测隔离进程级扩展装配

## 决策

双协议单测直接调用连接入口，不管理扩展宿主生命周期。仅在本测试文件中用函数级夹具暂时隔离
已有装配，令配置读取返回 `GatewayExtensionConfig(enabled=False)`，走真实禁用分支；用例结束
检查没有发布新装配，再由 `monkeypatch` 恢复原状态。保留真实的路由、消息分派、响应和关闭路径。
不增加等待时间，不在测试结束时关闭其他用例的宿主，不改全局 `conftest.py`。

这组测试验证原生传输，不能替代启用扩展的握手、请求、连接通知或生命周期测试。若增加依赖运行时
的用例，应在扩展测试中显式建立并释放其宿主。参见[问题与验证](../bugfix/channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md)。

## 2026-12-29：原生分发沿用同一隔离边界

HTTP 请求也可经 `intercept_gateway_http` 启动进程级宿主。将上述夹具移至
`tests/unit_tests/conftest.py`，改用 `usefixtures("native_web_transport")` 显式选择，
同时隔离并检查装配和本机 CLI。双协议和 HTTP Agent 身份模块整体使用；其余只标记直接分发的
测试类或函数。保留身份、用户面、发布、上传、写策略、出站和暂停的原断言。

不在全仓自动禁用扩展，也不替换分发或拦截函数。真实扩展事件、装配生命周期与 TLS 集成测试
仍按自身配置运行。沿用扩展运行时规约 `S_01_gateway-extension-runtime.md` 的 HTTP 原生回退
和单例生命周期；未改变生产行为。复现与覆盖范围见[故障记录](../bugfix/channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md)。

## 2026-12-30：原生 Web 握手、吊销和请求分发复用隔离

吊销测试同样直接调用 `handle_connection`，也没有负责关闭扩展的通道生命周期。
初版为双协议和吊销测试提取的渠道夹具已由上面的单测根夹具覆盖，改为直接使用
`native_web_transport`，不让子目录同名夹具遮蔽它。A4P 路由、会话、吊销和模式转发
按模块选择，消息追踪只由 `setup_trace` 引入，其余混合文件按类或函数选择。原生握手仍执行
已有的 AgentOS 认证、用户面和身份检查。扩展业务事件、真实监听器及其他渠道不使用这项隔离。

保留连接拒绝和请求拦截的显式替身，断言只有吊销前的 `r1` 到达拦截器。
不直接跳过 `ensure_extensions`，也不对全部渠道禁用扩展，以免掩盖真实接线回归。
沿用 `S_01_gateway-extension-runtime.md` 第 1、2、6、9 节的禁用、握手回退和单例行为。
不改变生产转发成本。顺序回归与状态恢复见同一故障记录。

## 2026-12-31：原生监听器启停与 WSS 鉴权各自准备运行环境

将 `native_web_transport` 扩展到四个启动 WebChannel 的监听器单测：停机清理、重复启动、
取消启动、应用构造失败。它们验证真实监听器，不应构建或接管进程级扩展与 CLI。其他监听器
和扩展测试不自动使用此夹具。停机清理场景在原 5 秒探测预算内等到 `on_connect` 和对应的
Pong，确认连接与路由已登记，再检查关闭码 1001、索引清空与端口可重绑。

首版在 WSS 握手前显式等待 `ensure_extensions()`，开启覆盖率后仍可能耗尽启动预算。
该用例验证原生鉴权，而扩展可以独立拒绝握手并返回同样的 401。将夹具移到 `tests/conftest.py`，
集成测试中仅此用例显式选用。仍走真实 TLS 和 WebSocket Upgrade，既检查 401，也检查原生
拒绝回调恰好执行一次。保留 15 秒就绪、5 秒握手时限。启用扩展的握手和生命周期继续由
`test_gateway_auth_points.py` 和 `test_gateway_extension_runtime_lifecycle.py` 验证。
沿用扩展规约第 1、2、6、9 节，不改变生产启停或认证行为。见[故障记录](../bugfix/channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md)。

## 2026-12-30：凭据网络契约与 E2A 回放

凭据测试自行启动 uvicorn 并挂载 Web 应用。保留真实握手、凭据剔除与注销路径，
用 `AsyncExitStack` 在创建各资源时登记清理：先停 uvicorn，再关通道，最后回收派发、
转发、客户端、StubAgentServer 和测试状态。进入测试和正常退出时检查没有进程级装配。
冷启动实测超过 5 秒，标记 `integration` 和 `slow`，不改变默认收集范围。

E2A 回放只直接送入 `chat.send` 帧，三个 `app_id` 场景复用 `native_web_transport`，
保留真实消息转换与回放断言。不在监听器测试中补关旧宿主，不修改 CLI 停机或 TLS 校验。

## 2026-12-31：凭据测试先装配扩展，再发起连接

通道登记清理并完成入站接线后，在建立网络连接前等待 `web_channel.start_extensions()`。
它只装配宿主，不提前发送首帧的连接通知。真实握手仍执行扩展鉴权和原生校验，沿用 10 秒超时。
本用例验证凭据传递和注销，不测冷启动耗时；禁用扩展会失去宿主生命周期覆盖，延长超时仍依赖运行环境。
握手超时对照和退出检查见[故障记录](../bugfix/channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md)。

## 2026-12-31：企业 HTTP 身份投影测试隔离扩展宿主

只给 `test_http_dispatch_identity_follows_the_trust_switch` 选用 `native_web_transport`。
这组用例直接分发 HTTP 请求，验证受信任头、路由和模板引用，不管理通道启停。
沿用原生 HTTP 回退路径和全部身份断言。扩展返回已验证身份的用例、WebSocket 用例和真实凭据网络
测试不使用这项新增标记，后者仍负责创建和释放自己的扩展宿主。顺序回归见同一故障记录。
