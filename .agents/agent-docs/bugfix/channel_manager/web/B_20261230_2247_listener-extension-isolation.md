---
id: B_20261230_2247_listener-extension-isolation
title: 共享端口测试首个连接在扩展冷启动时超时
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
designs: []
design_note: 只隔离本地监听测试不需要的扩展启动，不改企业鉴权、监听或扩展生命周期。
---

# 共享端口测试首个连接在扩展冷启动时超时

## 现象与根因

Windows、Python 3.11.18，主干 `2616fd3d5` 单跑 `test_enterprise_link_mtls.py` 时，
`test_enforced_web_channel_uses_mtls_on_the_shared_port` 第一次访问 `/api/v1/agent-templates`
间歇报 `httpx.ConnectTimeout`。同一文件其余 27 项通过。问题在握手前出现，
与[探针缺少 WebSocket 关闭帧](B_20261226_2005_websocket-probe-close.md)不同。

`WebChannel.start()` 同时安排扩展启动和监听。监听就绪不保证扩展导入完成。
一次失败中，首个请求在用例开始后约 3.05 秒发出，4.36、5.69、7.02 秒的主线程采样均在
`_bootstrap_extensions → ensure_extensions → install_gateway_extensions → GatewayRuntime.__init__`。
事件总线同步加载模块，占用处理本机连接的同一事件循环。另一轮等了约 4.6 秒才发出第二个请求，未超时。

## 修复决策

仅对 `_running_web_channel` 新建的实例替换 `ensure_extensions`。共享端口用例验证的是实际
HTTP、WebSocket 和证书角色边界，无需启动进程级扩展宿主。延长客户端等待仍会让结果取决于
扩展安装和导入时机，因此保留原超时；不替换服务器、证书、HTTP 客户端或企业策略。

## 回归证据与适用范围

在独立测试进程中用计数替身观测 `init_gateway_extensions`，主干 5 个监听场景触达 5 次，
修复后 0 次。两组各 5 项通过，类方法保持不变。实际监听回归见
[实施记录](../../../features/F_20261230_2247_listener-extension-isolation.md)。
若启动入口、监听就绪时序或用例需要的扩展能力改变，需重新验证这条隔离边界。
不据此推断产品冷启动已优化，也不解决 Python 3.14 下游校验证书缺少签发机构密钥标识的问题。
