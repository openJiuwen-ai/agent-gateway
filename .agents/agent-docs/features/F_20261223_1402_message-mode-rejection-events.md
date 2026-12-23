---
id: F_20261223_1402_message-mode-rejection-events
title: Team 与 PTC 模式拒绝回包共用事件发布逻辑
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_message_trace_pipeline.py
designs: []
design_note: MessageHandler 内部复用四条模式拒绝路径的回包逻辑，判断顺序和事件契约不变，无需独立设计。
---

# Team 与 PTC 模式拒绝回包共用事件发布逻辑

2026-12-23，Refs #121。转发循环在会话绑定后、GodView 注册前拒绝未知 Team / PTC 模式和
非流式渠道上的 Team / PTC 请求。四个入口原来分别组装消息、传递请求追踪并发布，容易遗漏同一处修订。

## 决策

- `_publish_mode_rejection` 统一请求 ID、渠道、会话、字典元数据、终态标记及显式追踪的传递。
  未知模式仍是 `ok=False` 的 `chat.error`，保留各自错误码及可选模式列表；不支持非流式请求时
  仍是 `ok=True` 的 `chat.final` 说明。四个入口保留各自的文本和发布后的告警。
- 不复用 `send_channel_notice` 或 `_publish_stream_error`：前者不能表达错误事件，后者涉及已建立的流路由。
  仍经 `publish_robot_messages` 发布，按 `S_01_processing-status-dedup` I-1，两类事件不参与状态帧去重。

## 验证与限制

- Windows、Python 3.14、仓库 `.venv`，使用锁定的上游源码和 `PYTHONUTF8=1`。
  `python -m pytest --no-cov -q -o log_cli=false` 定向运行 `tests/unit_tests/gateway/` 下的
  `test_message_trace_pipeline.py`、`test_ptc_mode_matrix.py`、`test_unknown_team_mode_rejection.py`、
  `test_non_stream_team_rejection.py`、`test_message_handler_processing_status.py`、`test_message_handler_mode.py`，
  基线 `25f42ec81` 加新增用例和候选各 218 项通过。新增四项走真实队列和转发循环，检查两类事件、
  追踪归属、路由信息及未注册 GodView。
- 候选另跑 `tests/integration/gateway/test_gateway_message_trace.py`，66 项通过，覆盖本地追踪链路回归。
  未运行全仓、真实 AgentServer 或外部渠道端到端测试。
