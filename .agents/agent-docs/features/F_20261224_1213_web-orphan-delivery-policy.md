---
id: F_20261224_1213_web-orphan-delivery-policy
title: Web 响应与事件共用请求断连续投规则
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/channel/test_web_outbound_request_fallback.py
designs: []
design_note: Web 模块内部收拢既有投递规则，不改变公开接口、协议或状态结构。
---

# Web 响应与事件共用请求断连续投规则

2026-12-24，基于 `f0ffd23cd`，Refs #121。

## 实施与决策

`ChannelManager` 投递的响应和流式事件都可能带着已失效的 `metadata.ws_id`。
原先 `WebChannel._send_message` 的两个分支分别判断何时允许回退、何时必须丢弃，
心跳标记还要在两处识别。现在无显式团队目标时，两处都由 `_resolve_orphaned_request`
决定接收者和投递层级。先查 A4P 改绑，再查重连后继。两者均未命中时，心跳事件
只允许唯一匹配的 WebSocket；其他帧只在 deferred 登记有效时按身份筛选订阅者。
心跳未命中也会摘除过期登记。无目标时只记录一次 `request-target-gone`，调用方直接返回。

这是断连策略的独立决定，不替代 [团队目标查找](F_20261223_1325_web-team-target-peers.md)
和[会话连接遍历](F_20261223_1752_web-session-clients.md)。团队事件和响应的优先级不同，
不合并整个发送流程，也不把 Web 专属的 HTTP 出站和后台轮次规则下沉到通用路由层。
中英文架构说明和中文 Web API §3.4、§4.9.5 按基线行为澄清断连条件，未改变契约。

## 验证与限制

Windows，仓库 `.venv` Python 3.14.0，`PYTHONPATH` 优先加载本工作树和钉住的
agent-core `c08d6f8a`、agent-protocol `3d70ab8a` 源码。使用 `python -m pytest -q --no-cov -o log_cli=false`：

- 原实现和候选均运行 `test_web_outbound_request_fallback.py` 与 `test_web_channel_orphan_routing.py`，
  含新增场景各 66 项通过。通过 `send` 比对同会话多窗口、HTTP 订阅者、不同用户、心跳歧义、
  投递层级和过期登记清理，收件人在广播入口采集。
- 候选 11 个单测文件共 428 项通过（含上述 66 项），还覆盖出站目标解析、中断合成、双协议、
  协作状态、WS 会话、A4P 身份、Web HTTP、流帧合并和处理状态请求 ID。
- `tests/integration/gateway/test_gateway_message_trace.py` 66 项通过，含本地 WebSocket 写出和取消。
  未跑全仓、黑盒 ST 或外部 AgentServer 联调；本地集成不证明生产断网重连送达。
- `scripts/check_no_jiuwenswarm_import.py --include-tests` 与干净基线均命中 7 处
  （6 处存量导入和 1 处测试解析报错），按 `--baseline` 对照新增 0 处。
