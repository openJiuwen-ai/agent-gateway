---
id: B_20261207_1444_team-pause-stream-scope
title: 团队暂停被拒或回包迟到时误撤接收流
type: B
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/message_handler, agent_gateway/channel_manager/web]
files:
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/channel_manager/web/outbound.py
  - tests/unit_tests/gateway/test_issue_5448_zombie_stream_terminal_frame.py
  - tests/unit_tests/gateway/test_message_trace_pipeline.py
  - tests/unit_tests/gateway/test_web_connect_interrupt_synth.py
  - tests/unit_tests/test_web_http.py
  - docs/zh/reference/e2a-protocol.md
  - docs/en/reference/e2a-protocol.md
designs: []
design_note: 按任务中已确认的修复方案落实，沿用现有暂停事件与协议。
---

# 团队暂停被拒或回包迟到时误撤接收流

## 现象与根因

[JiuwenSwarm #7869](https://gitcode.com/openJiuwen/jiuwenswarm/issues/7869) 的长稳记录中，AgentServer 因轮次不匹配拒绝暂停后，Gateway 仍撤掉接收流；另一次暂停等待期间进来的新请求也被一起撤掉。Gateway 将外层 `ok=true` 误作暂停成功，并在回包后按会话扫描流，而不是按发出暂停时的任务身份清理。前端还会提前收到默认成功的暂停事件。

## 修复决策

普通团队暂停只根据与暂停请求对应的业务结果撤流：外层 `ok` 与 `success` 必须为真，`work_stopped` 若存在也必须为真。`event_type` 和 `intent` 缺省或为 `null` 时兼容，非空值必须匹配；带 `queued=true`、`stop_confirmed` 或 `target_request_id` 的回包，以及本身指定 `target_request_id` 的请求，不确认团队暂停。发送前保存目标流的请求 ID 和任务对象，取消和回收时均核对对象身份。失败反馈不改运行态；新任务仍在运行时，抑制旧暂停的会话级成功与空闲事件。中断转发任务由 `_start_interrupt_task` 持有强引用直至完成，避免单 Agent 暂停/恢复的后台请求被回收。保留 #5448 的旧流收尾逻辑。

## 验证

- 基线：Gateway `develop` 的 `ca73ffdd14dd685cf3be5612c45f4f1c6526b510`，macOS / Python 3.12，使用本仓锁定依赖。新增首批用例修复前 9 项失败，复现拒绝后丢流、新流被撤和 Web busy 状态误写。
- 修复后定向回归覆盖拒绝后仍转发输出、迟到回包、新任务复用请求 ID、出站处理期间新流进入、空闲幂等暂停及原有终态收尾。扩大到 AgentClient、Web 专家路由和真实本地 WebSocket 集成测试后，组合重跑 279 项通过；模型列表集成用例第一轮曾超时，基线和修复版单独重跑均通过。
- `uv build --wheel` 成功；从 wheel 安装后重新运行暂停和 Web 状态回归，27 项通过。原长稳环境的完整回放和 Swarm wheel 依赖升级随 Gateway 发布验证。

## PR 检视修订（2026-12-07）

- 按 PR `!590` 的兼容性意见扩展旧版 `success=true` 回包覆盖，并验证显式不匹配、定向停止和仅排队结果不会撤团队流；按单 Agent 意见验证中断发送任务在 AgentServer 回包前保持强引用，同时保留既有前端回执行为。
- 修复后暂停流定向测试 26 项通过；出站阻塞用例增加放行后新轮 `chat.delta` 到达前端队列的断言。覆盖暂停、取消、链路追踪、AgentClient 和本地 WebSocket 的 7 个测试文件组合运行，292 项通过。
- 补充显式 `null` 类型标记的兼容用例后，暂停流和消息链路追踪组合重跑 63 项通过。
- 本次修订未重新执行完整 Swarm wheel 长稳；此前停止的 226 场景结果属于 PR 原候选 `9fd86b252`，不作为本修订验证证据。

## PR 检视修订（2026-12-15）

- Web 在缺少 `work_stopped` 时按已停止处理。未确认暂停时显式返回 `work_stopped=false` 和 `resumable=false`，在 `ok=true/false` 的结构化拒绝中保留业务原因。旧版成功回包按实际清理的活跃任务判断是否可续跑；已确认的定向停止只报告匹配的请求。
- HTTP `chat.interrupt` 在 `accepted` 后等待最终结果。新轮在暂停确认前或出站处理期间启动时，旧暂停成功只给原 HTTP 请求发送无 `event_type` 的 `res`，避免超时和前端重放；WebSocket 仍抑制过期的会话状态。
- 修复前复现回执缺字段、自然结束误报暂停、两种时序的 HTTP 等待超时。同步 `86a1358ea` 锁定依赖后，暂停流、Web 中断、消息追踪、流取消、Web HTTP、AgentClient 和真实 WebSocket 定向回归共 388 项通过。
- 扩展运行 `tests/integration/gateway/test_gateway_message_trace.py` 时 29 项失败、8 项通过；同环境下未修改的 `86a1358ea` 独立运行结果相同。控制面请求包含 `models.list` 等不采样方法，相关用例仍要求导出根 span。未改动追踪策略，未重跑 Swarm 整包长稳。

## PR 行评复查与 develop 同步（2026-12-15）

- 合入 `af0e32700` 后沿用 !888 的 Web 权威状态恢复逻辑。双 SSE 复现旧请求一直等待、新轮正常收到 `chat.delta`。确认暂停后按原 HTTP 请求的连接 ID 和会话关闭回复队列，队列已满时排空后退出；不向新轮发送空闲或错误事件，不关闭直播订阅。
- 复现取消、恢复或新一轮执行结束后旧暂停仍报告可续跑。仅跟踪各会话最新的待确认暂停，后续操作使旧回执过期。已确认的旧快照仍按任务身份清理，旧版通道由暂停请求统一判断是否补发空闲，防止恢复后旧流退出再次置闲。
- 仅剩 `attach_only` 时旧回包不再推断有活跃执行。双窗口同属 Web 渠道，不同 `ws_id` 的同会话流均被清理，保留原渠道与专家边界。
- 定向运行暂停流、Web 中断、追踪、流取消、Web HTTP、AgentClient 和真实 WebSocket 用例，415 项通过。未重跑 Swarm 整包长稳。

## release/0.1.2 回移（2026-12-15）

- 基于 `b283a7ff5` 回移 !590（`9f583fef8`）的团队暂停修复。发布分支没有 !888 的 Web 状态恢复逻辑，确认暂停后由网关在操作仍有效且会话无其他执行任务时补发空闲通知。被清理请求的 SSE 仍独立结束。
- 沿用发布分支锁定的依赖。验证暂停未被取代时只发布一次空闲，新轮在确认前或结果发布期间启动时最终保持忙碌，旧 HTTP 请求仍收到独立回执。暂停流、Web 中断、消息追踪、流取消、Web HTTP、AgentClient 和真实 WebSocket 定向回归共 388 项通过。
