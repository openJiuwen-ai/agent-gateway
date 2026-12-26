---
id: B_20261226_1949_delegated-stream-close
title: Runtime 流提前关闭后 HTTP 响应与会话保活延迟释放
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/delegated]
files:
  - agent_gateway/southbound/orchestration/delegated/router.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
designs: []
design_note: 在委托路由内部落实既有流关闭职责，不改变重发条件、会话亲和或对外协议。
---

# Runtime 流提前关闭后 HTTP 响应与会话保活延迟释放

## 现象与影响

从 `RuntimeRoutedAgentClient.send_request_stream` 读一帧就调用 `aclose()`，外层返回时底层 HTTP 响应仍开着。
普通路由与首帧前重试还留下活动目标和保活引用，紧接着的 `chat.interrupt` 有可能把已关闭流的 Pod 当作优先目标。
免路由请求没有保活，但同样延迟关闭 HTTP 响应。

## 根因与修复决策

`ManagedStream` 会关闭其直接持有的原生流，但 `DelegatedRouter` 仅用 `async for` 转发内层生成器。
外层在 `yield` 处收到关闭信号时，内层清理依赖后续事件循环调度，调用方不能通过等待外层关闭来确认资源已经释放。

首发与重试使用相同的 `aclosing` 入口持有 `_stream_with_touch`。免路由和带保活路径都显式管理 HTTP 流：
有 `aclose()` 时等待关闭，仅提供异步迭代能力的注入客户端仍可使用。原有 `finally` 释放当前流的目标和保活引用，
不提前释放其他并发流或团队延迟处理持有的引用。只关本次流，不关闭借用的 HTTP 客户端。

## 回归证据与适用范围

- Windows、Python 3.14.0，基线 `0aca99c8d` 与本次修复。`test_runtime_state_lifecycle.py` 经公开入口验证三条路径，
  改动前均在 `aclose()` 返回后观察到关闭记录为空；修复后关闭已完成，打断目标不再包含旧 Pod，最终 touch 使用实际路由。
  另覆盖没有 `aclose()` 的异步迭代器。
- 用 `HttpSseConnection` 配合模拟路由与 `httpx.AsyncByteStream` 重放。基线返回时未关闭响应、未登记已结束请求；
  修复后三条路径均完成关闭与标记，有路由时先关流再执行最终 touch。另验证同会话两流分别释放、等下一帧时取消、
  团队延迟保活单独释放，以及首帧后关闭抛错不重发。
- Runtime 扩展、南向业务分发与传输、路由契约、推送终止、AG-UI 和消息取消共 14 个测试文件，
  基线 606 项通过，修复后 610 项通过。未连接真实 Runtime 集群或 AgentServer。
- 后续若调整流包装、重试分支或保活引用计数，应在外层关闭返回时立即检查资源，不以等待垃圾回收后的结果替代。
