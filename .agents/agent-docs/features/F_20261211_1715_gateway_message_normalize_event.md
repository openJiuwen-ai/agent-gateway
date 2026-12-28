---
id: F_20261211_1715_gateway_message_normalize_event
title: Gateway 消息规范化事件边界纵切
type: F
author: GuoRen868
author_email: 1269192170@qq.com
modules: [agent_gateway/extensions_v2, agent_gateway/message_handler, agent_gateway/channel_manager/protocol/acp, agent_gateway/channel_manager/protocol/ag_ui]
files: [agent_gateway/extensions_v2/business_models.py, agent_gateway/extensions_v2/business_runtime.py, agent_gateway/extensions_v2/bootstrap.py, agent_gateway/extensions_v2/runtime.py, agent_gateway/extensions_v2/handler_ops/gateway_ops.py, agent_gateway/message_handler/message_handler.py, agent_gateway/channel_manager/protocol/acp/acp_connect.py, agent_gateway/channel_manager/protocol/ag_ui/adapter.py, agent_gateway/channel_manager/protocol/ag_ui/http.py, tests/unit_tests/gateway/extensions_v2/test_gateway_message_normalize.py, tests/unit_tests/gateway/test_message_normalize_boundary.py, tests/unit_tests/gateway/test_ag_ui_normalize_boundary.py, tests/unit_tests/gateway/test_ag_ui.py]
designs: []
design_note: 从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。
---

# Gateway 消息规范化事件边界纵切实施与决策归档

## 关联依据

- 设计：无独立设计文档；本次从候选边界方案中抽取 `gateway.message_normalize` 单事件，保留其已检视实现。
- spec：暂无对应模块 spec，契约以 `agent_gateway/extensions_v2/business_models.py` 与 `business_runtime.py` 为唯一来源。
- 日期：2026-12-11。
- 实际实施范围：仅 `gateway.message_normalize` 一个事件的契约、core-handler 封装、真实入口（消息主循环与 AG-UI HTTP）和测试；identity/admission/session_bind 等其他候选事件未纳入。

## 上下文与跨边界影响

- 事件输入 `NormalizeInput(BusinessContext, BusinessMessage)` 必须携带协议入口已解析的真实文本与富内容 parts；协议层原有文本转换（ACP `extract_prompt_content`、A2A parts 映射）保持不变。
- 结果 `NormalizedMessages | DirectResponse | Dropped | Rejected` 允许多条消息，按序由各协议自行消费；ACP 通过 `normalized_request_ids` 聚合多个子请求，仅在所有子请求完成后发送一次 JSON-RPC 结果。
- 插件 handler 可接管或经 `ops.normalize` 改写；`next_handler` 共享同一次 native 执行，禁止重复执行。可信上下文的替换在 core 与运行时两处校验。
- 已验证事实：消息主循环、AG-UI HTTP 两条真实入口均消费最终 typed 结果；终端结果不创建 session、不派发 agent、不保留旧副作用。

## 实际实现与开发决策

- core-handler 封装：`business_models.py` 定义 frozen dataclass 与 `EVENT_CONTRACTS`，`business_runtime.py` 提供 `Invocation`、`register_business_events`、`invoke_business`、`execute_operation`、`run_business_handler`。`invoke_business` 在未启用扩展时直接执行 native；启用后经 `ExtensionEventBus` 触发，并对非法输入/结果映射为 `Rejected`。
- 异常策略：native/core 抛出的域异常（如 AG-UI `AGUIError` 的 409）不再被插件 handler 包装成 `INTERNAL_ERROR`，由传输层按原状态码处理；仅插件自身异常映射为 typed 拒绝。
- 消息主循环：抽出 `_normalize_chat_message` / `_consume_normalized_messages` / `_dispatch_agent_message`，非 CHAT_SEND 分支复用唯一派发实现。入站 pipeline 异常沿用基线降级转发（记录日志后继续），不因规范化引入可用性回归。
- ACP：`DirectResponse` 先同步入队 final，再发送 idle 状态，避免 idle 提前 `end_turn` 导致本地提示丢失；子流收到 final 即完成自身子上下文，父请求在最后一个子请求完成时统一回结果；`session/cancel` 递归清理多消息子上下文，中断结果按父请求去重。
- AG-UI：terminal 输入先按原生规则执行 `normalize_input` 校验，再在 `events()` 中产生 RUN_STARTED→TEXT/RUN_ERROR→RUN_FINISHED；`DirectResponse` 把本次输入与 assistant 轮次以 local 标记写入线程历史，供客户端历史对齐但不参与宿主历史核对，下一次 native run 可正常续接；空输入沿用 `EMPTY_INPUT` 400。
- AG-UI overlay：扩展改写后的 parts 在拼接前按 text-only 契约校验，非文本 part 直接 `NOT_SUPPORTED`（与 `assemble_input` 一致）；其余结构无法按 AG-UI schema 解析时返回 400 `BAD_REQUEST`，不再落到 500 内部错误。
- 失败/拒绝语义：非 ACP `Rejected` 保留错误码；`DirectResponse` 增加可选 `reason`，恢复 `/review` 非法指令与 `/security-review` 无法执行的原有 outcome 语义，并校验响应文本类型。

## 与设计的偏差

无独立设计，不适用。实现上保留协议入口原有文本转换，而非将转换延迟到 native 内，以保证事件输入即真实业务文本。

- AG-UI 用户输入放宽：`text`-parts 形式的用户消息由基线拒绝改为接受并拼接为文本，`test_ag_ui.py` 相应移除旧的参数化拒绝行；非文本 parts 仍按原文拒绝。这是有意的输入放宽，不是纯重构。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-11 单事件边界套件 | 隔离工作树 `_gateway_normalize_20261211`，基线 `d7ee3667d`（最新 develop） | `pytest tests/unit_tests/gateway/extensions_v2/test_gateway_message_normalize.py tests/unit_tests/gateway/test_message_normalize_boundary.py tests/unit_tests/gateway/test_ag_ui_normalize_boundary.py tests/unit_tests/gateway/test_ag_ui.py tests/unit_tests/channel/test_acp_channel.py tests/unit_tests/gateway/test_app_gateway_acp.py -q --no-cov` | 209 passed | 无 |
| 2026-12-11 gateway + channel 全量单测 | 基线 `a7527bc91`（全量套件基线；其后 14 个 develop 提交已由定向套件复跑覆盖） | `pytest tests/unit_tests/gateway tests/unit_tests/channel -q --no-cov`，日志 `_gateway_boundary_evidence/normalize_rebase_20261211.log` | 6029 passed，20 skipped，24 failed | 24 项与本次改动无关：1 项文件传输时序用例单独复跑 3 次通过；12 项 trajectory/用户面路由用例单独复跑通过（全量顺序/Origin 状态污染）；11 项环境类用例（dotenv、mTLS、进程锁、CRLF、DingTalk）在基线对照中复现 |
| 2026-12-11 编译检查 | 同上 | `python -m compileall -q agent_gateway/extensions_v2 agent_gateway/message_handler agent_gateway/channel_manager/protocol/acp agent_gateway/channel_manager/protocol/ag_ui` | 通过 | 无 |

### 可见行为、副作用与证据有效范围

- 消息主循环：pipeline 仅执行一次、插件改写生效、agent 仅收到最终消息；Dropped/Rejected/空消息不派发；DirectResponse 走 channel notice；多消息各自唯一 id 派发。
- ACP：真实 `handle_jsonrpc_request` + `send_message` 覆盖 DirectResponse 先 final 后 idle、取消递归清理子上下文；多消息仅完成一次 JSON-RPC 结果。
- AG-UI：真实 HTTP 入口覆盖 native/rewrite/multiple/direct/drop/reject/empty 七种模式，以及 DirectResponse 后下一 run 可续接。
- 证据对应当前 PR 分支提交；不覆盖 A2A 与 Web 渠道对多消息结果的消费（由协议相关方另行实现）。

## 验证结论

- 已证明范围：单事件契约、可信上下文校验、native 单次执行、两条真实入口的终端结果与副作用、ACP 多消息聚合与清理。
- 未覆盖或未通过的承诺：A2A/Web 多消息消费、独立 Ops 经 EventHandlerOpsBuilder 的端到端用例未单独补充。
- 可支持的交付判断：满足单事件纵切的交付条件；全量套件失败项已与基线对照，不阻塞本次范围。

### 覆盖与资料同步

已盘点并验证 `extensions_v2`、`message_handler`、ACP、AG-UI 四个模块的改动路径；未修改仓库级 AGENTS/spec。A2A 与 Web 多消息消费为明确排除项。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| A2A/Web 多消息结果消费 | 范围外，协议相关方实现 | 这两个入口暂按单消息路径工作；不会伪造 typed 成功 | 对应协议改造时补充行为测试 |
| `credential_network` 组合运行握手超时 | 已知环境抖动 | 单独重跑通过，不影响本次改动 | 出现时单独复跑确认 |
| 全量套件 24 项失败 | 单独复跑通过或基线可复现 | 与本事件无关；已按 flaky、顺序污染、环境三类归因 | 由对应模块维护者处理 |

## 2026-12-26 规范化子请求追踪测试

`test_dispatched_normalization_defers_request_trace_completion` 在流式任务退出活动表时就检查计数，
但子请求持有的追踪引用要等任务完成回调才释放。在 `0aca99c8d` 记录 `TraceOperation` 的增减，
单条和两条流式消息均在响应队列清空后仍持有慢写回复和最后一个子请求，回调执行后由 2 降至 1。
未发现生产泄漏。

测试通过客户端替身在各子任务上登记完成通知，核对通知与 `chat.final` 的请求 ID 集合一致，
再排空剩余响应并验证慢写回复释放前后的计数。无需轮询处理器私有任务表，也不靠固定延时或
等待计数达到预期来决定何时断言。仅修改测试，不改变事件、派发或生产追踪时序。

Windows Python 3.14，`PYTHONUTF8=1`，`pytest --no-cov -q -o log_cli=false`：
`tests/unit_tests/gateway/` 的 `test_message_normalize_boundary.py`、`test_message_trace_pipeline.py`、
`test_session_input_forwarding.py`、`test_gateway_telemetry.py` 和 `test_web_trace.py`，基线
186 通过、2 个流式参数失败，候选 188 通过。`tests/integration/gateway/test_gateway_message_trace.py`
在候选 72 通过。单条与两条、流式与非流式各重复 10 次通过；在进程内分别禁用派生引用释放、
响应追踪持有，8 组负向对照均触发断言。若客户端执行移到独立任务，需重新核对通知归属。
