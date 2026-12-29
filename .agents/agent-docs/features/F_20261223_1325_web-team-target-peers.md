---
id: F_20261223_1325_web-team-target-peers
title: Web 响应和事件共用团队投递目标查找
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/gateway/test_web_channel_orphan_routing.py
designs: []
design_note: 仅统一 Web 内两处相同的目标查找，保留各自的请求优先级、未命中回退与协议。
---

# Web 响应和事件共用团队投递目标查找

2026-12-23，Refs #121。首次记录 Web 内部的目标解析复用。

## 决策

`SessionDispatcher._send_to_container` 携带 `RoutingTarget` 调用 `WebChannel.send`。
响应和事件各自实现了物理连接优先、未命中再查逻辑路由的规则。现在两处都调用
`_peers_for_routing_target`：用 `_lookup_peer` 解析 WebSocket 或 HTTP 出口，找不到时
按 `routing_keys` 获取未关闭的 WebSocket，多个桶的结果按原有集合语义去重。

只抽共同的两级查找。响应先查 `metadata.ws_id`，事件先查团队目标；未命中回退、
投递等级、日志和投影仍由各分支负责。`F_20261222_2316_tui-target-socket-resolution`
中 base 和 TUI 只解析 WebSocket 的决策仍有效，不把 HTTP 出口引入共享通道。

## 验证

Windows / Python 3.14，基线 `25f42ec81`，优先加载锁定的 agent-core 和 agent-protocol 源码。
原实现带新增优先级用例，Web 孤儿路由文件 45 项通过。候选运行孤儿路由、出站解析、中断合成、
双协议、协作状态、WS 会话、A4P、共享目标解析与 Web HTTP 单测，399 项通过。
`test_gateway_message_trace.py` 中注册方法单次响应写出和关闭追踪的流投递集成测试 31 项通过。

同进程对照 `send`，覆盖响应和事件、4 种请求来源、7 种物理目标、5 种路由键组合及 2 种会话。
560 组收件人、帧内容、解析结果和剩余 HTTP 注册项均与基线一致，含 60 组无投递和 120 组双目标。
差分在入队处采集，不代表真实网络投递；未跑全仓和外部 AgentServer 联调。
