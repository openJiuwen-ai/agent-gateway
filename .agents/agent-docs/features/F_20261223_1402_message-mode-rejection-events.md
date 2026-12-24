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
  仍是 `ok=True` 的 `chat.final` 说明。初版由四个入口分别提供提示文本并在发布后记录告警。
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

## !1245 检视修订

四个入口显式传入 `event_type` 和已判定的 `mode`（`team` 或 `ptc`）。`_publish_mode_rejection` 按事件类型
选择回包字段及 `ok`，不再从可选错误码推断事件类型；按模式选择提示、合法输入列表和错误码，并在发布后统一告警。
直接使用入口判定的模式，避免将 `code.team` 等别名按前缀误分类。未知模式的提示仍回显去除首尾空白的原始输入。

同一环境下，修订前 `a0cb46a2d` 的上述单测 218 项通过。补充 `code.team`、`ptc.code` 转发场景及错误回显、
错误与正文互斥断言后，修订版 220 项单测、66 项追踪集成测试通过。未运行全仓及真实对端测试。
