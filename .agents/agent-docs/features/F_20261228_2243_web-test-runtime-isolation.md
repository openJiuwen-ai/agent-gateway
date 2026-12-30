---
id: F_20261228_2243_web-test-runtime-isolation
title: Web 原生传输与请求分发单测隔离进程级扩展装配
type: F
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
design_note: 仅限定原生传输单测的运行环境，不改变生产路径或扩展契约。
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
