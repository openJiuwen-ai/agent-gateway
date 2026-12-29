---
id: F_20261223_1752_web-session-clients
title: Web 会话投递共用活跃连接遍历
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/channel/test_web_outbound_request_fallback.py
designs: []
design_note: 仅复用 Web 内部会话连接的遍历，不改变投递策略、协议或注册表结构。
---

# Web 会话投递共用活跃连接遍历

## 实施与决策

2026-12-23，基于 `ffd2a341f`。普通会话投递、deferred 回退、会话事件和消息状态通知
原来分别遍历路由桶并跳过关闭的 WebSocket。四处改用 `_iter_open_session_clients`，
只逐项匹配会话和连接状态，不跨 `await` 迭代。保留各入口原有的会话 ID 处理、身份过滤、
集合去重和 HTTP 出站选择。`session.message.updated` 仍按 owner 定向，匿名与显式 `local`
仍有区别，见 `docs/zh/reference/gateway-web-api.md`。不改变团队目标查找
（`F_20261223_1325_web-team-target-peers`），也不引入需要同步维护的会话索引。

## 验证与限制

- Windows、Python 3.14.0，core `c08d6f8a`、protocol `3d70ab8a`。`pytest -q --no-cov -o log_cli=false`
  运行 `tests/unit_tests/channel/` 下 `test_web_outbound_request_fallback.py`、`test_web_channel_symphony_status.py`，
  `tests/unit_tests/gateway/test_web_channel_orphan_routing.py` 与 `tests/integration/gateway/test_gateway_message_trace.py`。
  基线 152 通过，候选 153 通过。新增用例在原实现也通过，验证事件发送期间新增的连接不会收到当前事件，
  同一连接跨键只投一次，其他会话、关闭连接和 HTTP 出站不接收该事件。
- 同进程下对照新旧四个查询入口，使用重复登记的 WS 和 HTTP 出站，覆盖两种 edition、
  不同会话、空白、关闭状态和 owner 组合，312 组收件人集合相同。此项只比较目标选择，
  不证明真实网络送达；未跑全仓或外部 AgentServer 联调。
