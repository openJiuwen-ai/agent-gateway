---
id: B_20261226_1941_http-sse-cancellation-owner
title: HTTP 流重试后旧清理任务提前解除迟到帧过滤
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/http_sse.py
  - tests/unit_tests/gateway/test_southbound_transport.py
  - tests/unit_tests/enterprise/audit/test_gateway_audit_events.py
designs: []
design_note: 仅修正 HTTP 连接内取消标记与到期清理的归属，沿用原有重试条件、两秒窗口和帧格式。
---

# HTTP 流重试后旧清理任务提前解除迟到帧过滤

## 现象与影响

`DelegatedRouter` 在首帧前遇到可重试的建连失败时，清除失败尝试的标记，用同一业务请求 ID 重新路由。
如果重试在原两秒窗口内结束，旧清理任务仍会按 ID 删除新标记。此时其他 SSE 流中携带该 ID 的迟到帧会被放行。
在基线 `0aca99c8d` 上用 HTTP 替身触发建连失败，约 1 秒后重试成功，再过 1.25 秒已能读到迟到帧。

## 根因与修复决策

原来的标记集合与延时任务集合没有一一对应关系。只删除标记无法撤销对应的到期动作。
`HttpSseConnection` 改为每个已结束的请求 ID 持有一个事件循环计时器；清除标记时取消对应计时器，
断开时逐个取消并清空。登记、删除和到期回调在同一事件循环内同步执行，不再需要流锁或后台睡眠任务。
保留 `clear_stream_cancelled` 的异步调用方式和重复登记不延长窗口的语义。只测单次请求的审计替身不再构造这些私有字段。

## 回归证据与适用范围

- `tests/unit_tests/gateway/test_southbound_transport.py::test_old_expiry_cannot_clear_reused_stream_id`：
  控制事件循环时间，通过 HTTP 替身和 SSE 解析器检查重试、断开后复用、无关帧和新窗口到期。
  改动前重试分支收到 `shared` 和 `other`，改动后此时只收到 `other`；断开分支前后均通过。
- 用 `DelegatedRouter.send_request_stream`、模拟路由和 HTTP 传输重放，首个目标拒绝连接，重选目标后收到正常帧；
  1.25 秒时过滤迟到帧而保留其他帧，重试结束超过两秒后可再次接收。另验证提前关闭 100 条流，
  重复清除其中 50 条，HTTP 关闭抛错时剩余 50 个计时器均撤销且异常透传。
- Windows、Python 3.14.0，南向传输、业务分发、Runtime 扩展、审计及企业链路共 15 个测试文件。
  基线 397 项通过，本次修复 399 项通过；两边 `test_enterprise_link_mtls.py` 均有 6 项失败：
  2 项证书缺少 Authority Key Identifier，4 项 WebSocket 未收到关闭帧。
- 未对接真实 Runtime 集群或 AgentServer。更改请求 ID 复用、重试条件或到期方式后需重验。
