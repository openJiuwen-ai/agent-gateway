---
id: B_20261230_1300_managed-ws-retry-guard
title: 托管 WebSocket 退役后仍向旧目标重试握手
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data, southbound/orchestration/managed]
files:
  - agent_gateway/southbound/data/managed_websocket.py
  - agent_gateway/southbound/orchestration/managed/client.py
  - tests/unit_tests/extensions/test_agentos_router.py
  - tests/unit_tests/gateway/test_managed_websocket_pool.py
designs: [D-20261230-1257-managed-ws-retry-guard]
---

# 托管 WebSocket 退役后仍向旧目标重试握手

2026-12-30，本机复现。`close` 和 `close_all` 会移除连接尝试并取消等待者共享的 Future，
但握手循环运行在首个请求的任务中。原先只在进入循环前和发布前检查尝试，代理暂时不可用时，
已退役的请求依然可以重试。异步校验运行实例期间尝试也可能被同名替换。

## 修复和回归

在每次重试创建连接前复查原尝试及实例，校验返回时再次比对尝试身份。保留发布前检查，
因为已经发出的握手仍可能在关闭后成功返回。见[资源边界](../../specs/southbound/S_02_adx-managed-client.md)。

- 旧实现中，502 退避时关闭单实例、关停客户端或摘除运行实例，三例均创建第二个连接；
  校验期间替换尝试的用例还记录到一次旧拨号。候选四例均通过，替换连接留在缓存。
- 本机 WSS 代理、模拟 E2A 和 ADX 控制接口。经单次和流式公开入口发起请求，首个握手等待关闭后
  返回 503，缩短重试间隔。两种入口分别组合单实例关闭和整体关停，每种三轮。基线十二轮均有一次
  额外握手并连接后端，候选十二轮都没有额外握手。两侧均无业务请求、无残留缓存，结果为 `AgentDeleted`。
- 不关闭的对照中，两侧单次和流式各三轮均有两次握手、一次后端连接和一次业务请求；
  单次成功，流式依次收到序号 0、1、2。

环境、实现与限制见[实施记录](../../features/F_20261230_1300_managed-ws-retry-guard.md)。
