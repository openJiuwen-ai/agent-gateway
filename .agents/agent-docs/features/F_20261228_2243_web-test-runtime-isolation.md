---
id: F_20261228_2243_web-test-runtime-isolation
title: Web 原生双协议单测隔离进程级扩展装配
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - tests/unit_tests/channel/test_web_channel_dual_protocol.py
designs: []
design_note: 仅限定原生传输单测的运行环境，不改变生产路径或扩展契约。
---

# Web 原生双协议单测隔离进程级扩展装配

## 决策

双协议单测直接调用连接入口，不管理扩展宿主生命周期。仅在本测试文件中用函数级夹具暂时隔离
已有装配，令配置读取返回 `GatewayExtensionConfig(enabled=False)`，走真实禁用分支；用例结束
检查没有发布新装配，再由 `monkeypatch` 恢复原状态。保留真实的路由、消息分派、响应和关闭路径。
不增加等待时间，不在测试结束时关闭其他用例的宿主，不改全局 `conftest.py`。

这组测试验证原生传输，不能替代启用扩展的握手、请求、连接通知或生命周期测试。若增加依赖运行时
的用例，应在扩展测试中显式建立并释放其宿主。参见[问题与验证](../bugfix/channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md)。
