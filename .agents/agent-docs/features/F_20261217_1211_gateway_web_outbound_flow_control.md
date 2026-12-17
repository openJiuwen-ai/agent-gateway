---
id: F_20261217_1211_gateway_web_outbound_flow_control
title: Gateway WebSocket 出站流控第一阶段实施记录
type: F
author: yechenzhen
author_email: yechenzhen1@huawei.com
modules: [agent_gateway/routing, agent_gateway/channel_manager/web, agent_gateway/channel_manager]
files:
  - agent_gateway/routing/ws_outbound_buffer.py
  - agent_gateway/routing/base_ws_channel.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/channel_manager/channel_manager.py
  - tests/unit_tests/routing/test_ws_outbound_buffer.py
  - tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py
  - tests/unit_tests/channel/_web_channel_factory.py
  - docs/zh/reference/gateway-web-api.md
designs:
  - D-20261217-0919-gateway-web-outbound-flow-control
design_note: 设计由用户提供（本地文件），编写时不在 agent-gateway 与 jiuwenswarm 任一仓库的 develop 上；从其模块写法和文内链接判断属于 jiuwenswarm 仓库。
---

# Gateway WebSocket 出站流控第一阶段实施与决策归档

## 关联依据

- 设计：`D-20261217-0919-gateway-web-outbound-flow-control`《Gateway WebSocket 出站流控与流式事件批量传输方案》（作者 douran，2026-12-17 初稿，状态 draft）。设计原文不在本仓，本记录只引用其标识。
- spec：本仓尚无描述 Web 出站缓冲的 spec，本次未新增。用户文档 `docs/zh/reference/gateway-web-api.md` 的背压与配置开关两节已同步。
- 日期：2026-12-17。
- 实际实施范围：设计 5.1 节的第一阶段（有界缓冲与过载处理）和 5.3 节中的日志调整，全部位于 agent-gateway。设计 5.2 节的批量传输（`event_batch_v1`）、前端改动和 Swarm 依赖更新均未实施。

## 决策归属与关系

本仓此前没有针对 Web 出站缓冲的实施记录。本记录是 `D-20261217-0919-gateway-web-outbound-flow-control` 第一阶段的新实施记录；设计中的其余部分仍以该设计为准。

## 上下文与跨边界影响

- 已证实：每条 WebSocket 连接的出站队列容量为 512 帧，入队使用 `put_nowait`，队列满时丢弃当前帧并记录告警。2026-12-15 的现场日志中，同一连接共丢弃 33,538 帧，占派发帧数的 55.8%，其中一个请求的 `chat.final` 和两帧 `chat.processing_status` 也在其中。
- 已证实：出站合并要求相邻两帧除 `content` 外的 payload 完全一致，AgentServer 的流式帧带有逐帧变化的 `output_order`、`runtime_event` 和 `timestamp`，因此这些帧从不合并。
- 已证实：前端的续传位置只增不减。被跳过的帧位于续传位置之前，重连后不会重放。
- 推断：ChannelManager 的分发循环由所有连接共用。在该循环中等待慢连接腾出空间会拖慢其他会话。设计据此选择不等待，本实施沿用该选择。
- 待核实：客户端读取速度的瓶颈在每条消息的开销还是每个事件的处理耗时。这决定后续批量传输能否让客户端跟上。

跨边界变化：产生方是 Web 通道的出站路径，载体是每连接的出站缓冲，消费者是浏览器 WebSocket 连接。连接过载后以 1013 关闭，浏览器沿用现有的重连和按序号续传流程，AgentServer 的重放窗口和会话历史负责补齐。Gateway 到 AgentServer 的接口和事件格式没有变化。

## 实际实现与开发决策

1. 新增 `agent_gateway/routing/ws_outbound_buffer.py`。`WsOutboundBuffer` 按条数和字节数同步判断能否接纳一帧，帧在它的写入轮次结束前一直占用预算，因此预算覆盖排队中和正在发送的帧。`OutboundBudget` 取设计的初始值：普通事件 512 条、2 MiB，预留 64 条、512 KiB。
2. `BaseWsChannel` 新增 `_new_send_queue` 接入点，默认仍返回 512 帧的 `asyncio.Queue`。`WebChannel` 默认返回 `WsOutboundBuffer`，TUI 等其他渠道的路径不变。
3. 帧分类由 `WebChannel` 完成：`chat.delta` 和 `chat.reasoning` 是普通事件；`chat.moa_status` 是可选提示；其余事件（包括未知事件和 RPC 响应）都是关键帧。
4. 关键帧先使用普通预算，不够时才使用预留；普通事件和可选提示不能使用预留。关键帧放不下时先淘汰队列中的可选提示，仍然放不下才过载。被淘汰的提示如果属于某个请求的追踪，同时释放它的投递计数，原因记为 `notice_evicted`。
5. 放不下的第一帧让这条连接停止接纳，之后到达的帧一律拒收，连接上不再出现"跳过一段后继续发送"的情况。
6. 写入协程在连接停止接纳后继续发送已接纳的帧，从停止接纳起最多再用 5 秒：每一帧的发送超时不超过剩余的排空时间，过载那一刻正在发送的帧仍按单帧 10 秒超时处理。队列发空或排空时间用完，用关闭码 1013 关闭连接，关闭原因为 `Outbound queue <原因>`。单帧发送超过 10 秒、入队时编码失败，同样停止这条连接。
7. 帧在接纳时编码一次，发送时若该帧没有与其他帧合并则直接复用编码结果。
8. `GATEWAY_WEB_OUTBOUND_FLOW_CONTROL=0` 或 `WebChannelConfig.outbound_flow_control=False` 时，新连接退回原来的 512 帧队列。
9. 观测：`ChannelManager` 逐帧记录的派发日志从 INFO 降为 DEBUG；每条连接的停止接纳和拒收汇总最多每 5 秒记录一条告警，关闭连接时记录一条汇总，均不含正文。

沿用设计的部分：预算数值、不等待公共分发循环、过载后显式断连、关键帧预留。开发中新增的选择：排空时间上限 5 秒、关闭等待上限 0.25 秒、汇总日志间隔 5 秒、关闭原因的文本格式，以及回退开关的环境变量名。

## 与设计的偏差

| 原方案 | 实际做法 | 原因及影响 |
| --- | --- | --- |
| 5.1 节"达到普通预算后仍可接纳关键事件"，同时写"任一预算耗尽即停止接纳普通事件" | 普通事件放不下时立即过载；可选提示放不下时直接丢弃，不过载 | 流式帧带有续传序号，跳过任何一帧都会留下无法补回的缺口，所以它与关键帧一样不能被跳过。只有不携带序号的可选提示可以丢弃。 |
| 5.1 节"允许 writer 在有限时间内排空已接纳前缀" | 排空时间上限为 5 秒 | 设计未给出数值。5 秒是初始值，需要压测校准。 |
| 5.3 节要求采集排队与发送耗时分位数、事件循环延迟、断连及恢复结果 | 只记录接纳数、拒收数、丢弃的提示数、队列峰值、停止原因和关闭汇总 | 分位数和事件循环延迟需要指标采集设施，本仓当前没有对应入口；恢复结果发生在前端，Gateway 观测不到。 |
| 5.2 节批量传输、6 节第 2 和第 3 步 | 未实施 | 需要前端支持新的封装格式并增加连接协商，属于后续工作。 |

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-17 / 缓冲组件与 Web 通道过载行为 | 分支 `fix/web-outbound-flow-control`，基于 upstream develop `614d7c7ad`；macOS，Python 3.11.14，回环假套接字 | `.venv/bin/python -m pytest --no-cov -q tests/unit_tests/routing/test_ws_outbound_buffer.py tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py` | 33 项通过，其中本次新增 21 项 | 未覆盖真实网络、真实浏览器和 AgentServer |
| 2026-12-17 / 渠道、路由和 Web 追踪相关套件 | 同上 | `.venv/bin/python -m pytest --no-cov -q tests/unit_tests/channel tests/unit_tests/routing tests/unit_tests/gateway/test_web_trace.py tests/unit_tests/gateway/test_web_channel_orphan_routing.py tests/unit_tests/gateway/test_outbound_lifecycle.py tests/unit_tests/gateway/test_web_connect_interrupt_synth.py` | 1032 项通过，13 项跳过 | 企业版 HTTP/SSE 出站路径未改动，也没有单独验证 |
| 2026-12-17 / 全量单元测试 | 同上，最终代码 | `.venv/bin/python -m pytest --no-cov -q tests/unit_tests` | 8762 项通过，17 项跳过，没有失败 | 运行前需要安装 `test` 可选依赖（`uv sync --extra test`），否则有 26 个文件在收集阶段报缺少依赖；`tests/integration` 和 `st_test` 未运行 |

新增测试覆盖：条数预算、字节预算、单帧超出预算、关键帧使用预留、关键帧优先占用普通预算、关键帧淘汰可选提示、可选提示被丢弃、帧在写入轮次结束前占用预算、满额缓冲仍能接收退出请求、编码失败；慢连接过载时快连接不受影响、最终回答在普通预算用满后仍按序送达、过载后不再投递、拒收日志限频、发送超时关闭连接、编码失败关闭连接、注销时排空停止的缓冲、环境变量回退到旧策略。

### 可见行为、副作用与证据有效范围

用户可见的变化：客户端读取速度低于 AgentServer 发送速度时，连接不再静默缺少内容，而是在缓冲用满后断开，浏览器重连并续传。日志中的 `outbound queue full, dropping frame` 在 Web 连接上不再出现，取而代之的是 `outbound buffer stopped` 和 `outbound connection closing` 两条汇总告警。TUI 连接的行为不变。

以上证据来自回环假套接字上的单元测试，入口是 `WebChannel` 的入队和写入路径。预算数值、排空时间、关闭等待时间都是初始值，没有经过真实流量校准。依赖版本、浏览器实现或 AgentServer 重放窗口变化后，需要重新验证过载后的恢复效果。

## 验证结论

- 已证明范围：缓冲按条数和字节预算接纳帧，关键帧有预留，放不下的帧只让本连接过载，过载后不再投递并以 1013 关闭，其他连接不受影响，回退开关有效。现有渠道、路由和追踪测试没有回归。
- 未覆盖或未通过的承诺：设计 7 节中要求真实 WebSocket、Web 消费端、四会话长稳和 30 分钟运行的场景均未执行。设计 5.2 节的吞吐目标尚未实施，无法验证。
- 可支持的交付判断：第一阶段可以作为"过载可观测、不静默丢帧"的改动评审。它不能让慢客户端跟上快速的流式输出，该目标依赖尚未实施的批量传输。

### 覆盖与资料同步

已盘点并理解 `routing/base_ws_channel.py`、`channel_manager/web/web_connect.py` 的出站路径及其现有测试。已验证的范围见上表。已同步 `docs/zh/reference/gateway-web-api.md` 的背压与配置开关两节；`docs/en/reference/` 没有对应的 Web 接口文档，无需同步。本仓没有描述 Web 出站缓冲的 spec，本次未新增。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 批量传输（设计 5.2 节） | 未实现，属于设计第二阶段 | 客户端持续慢于 AgentServer 时，连接会在缓冲用满后反复过载断连，直到本轮输出结束 | 实现连接协商与 `event_batch_v1` 封装，前端按序拆开处理 |
| 两个会话交错在同一条连接上时的批量效果 | 设计留待后续，未实现 | 按"请求变化即封批"的规则，用 2026-12-15 日志推算，最忙的 30 秒内每秒仍需 290–415 条消息 | 按请求分别攒批后重新推算，并用真实前端验证 |
| AgentServer 重放窗口只有最近 2,048 个事件 | 不在本仓，未修改 | 每秒 450 帧时约覆盖 4.5 秒，断连时间更长时缺口只能靠会话历史补齐 | 在 jiuwenswarm 评估窗口容量，或让过载断连少发生 |
| 单帧大于连接总预算 | 按设计处理为过载 | 这样的帧每次重连都会再次过载，连接无法恢复 | 上线前用真实工具结果的分布校准预算；前端对持续过载停止自动重连 |
| 预算、排空时间、关闭等待时间均为初始值 | 未压测 | 取值不合适会造成不必要的断连或过长的排空等待 | 按设计 7 节做单会话、双会话、四会话压测后校准 |
| 与 MR !945 的关系 | 未决 | MR !945 采用在分发循环里等待的做法，与本实施的方向相反，两者修改同一批函数。新缓冲的退出请求不占预算，满额时也能收尾；TUI 和回退开关使用的旧队列仍有 MR !945 所修复的收尾等待问题 | 评审时确定取舍；若保留旧队列路径，可单独采纳 MR !945 中连接收尾的修复 |

## 实施演进与修订（发生时填写）

### 2026-12-17 按 !964 的检视意见补上提示淘汰时的追踪结算，并让排空时限逐帧生效

- 原结论与适用范围：`WsOutboundBuffer._evict_notices` 为关键帧腾出预算时丢弃队列中的可选提示，只归还预算，不处理这些提示携带的追踪操作。`_write_budgeted_frames` 在每一轮写入结束后才检查 5 秒排空时限，一轮之内的帧都按单帧 10 秒超时发送。
- 新证据与原因：atomgit-bot 对 !964 的自动检视指出两处问题。被淘汰的提示如果属于某个请求的追踪，入队时已经执行过 `retain_delivery()`，淘汰后没有对应的 `release_delivery()`，这个请求的投递计数回不到 0，只能等写入协程退出时记为 `incomplete` / `writer_stopped`；旧队列路径在同样的场景下会释放计数。排空时限按轮检查时，一轮之内的帧不受时限约束，过载连接的关闭时间可能超过文档承诺的 5 秒。
- 最终变化：`WsOutboundBuffer` 新增 `on_evicted` 回调，按队列顺序交出每一条被淘汰的提示；`WebChannel` 用它对带追踪的提示调用 `release_delivery(reason="notice_evicted")`。连接停止接纳后，每一帧发送前计算从过载起的剩余排空时间，并把它作为这一帧的发送超时，上限仍是 10 秒；剩余时间用完就不再发送，直接关闭连接。`BaseWsChannel._write_frame` 为此增加 `timeout` 参数，默认值仍是 10 秒。
- 旧结论的效力：上述两处已被替代。检视意见估计一轮最多包含 32 帧、可耗时数百秒，这个估计偏大：`_coalesce` 把可合并的帧并成第一帧的一次写入，遇到第一个不能合并的候选帧就停止并把它放在这一轮末尾，所以一轮最多两次写入，修复前最多超出时限约 20 秒。时限只在整轮结束后才检查这一点属实，修复方式不因这个估计而改变。
- 影响与同步：过载那一刻正在发送的帧，超时在它开始发送时已经确定，仍按单帧 10 秒处理，之后的帧才受 5 秒时限约束。已同步 `docs/zh/reference/gateway-web-api.md` 的过载处理一条，以及本记录"实际实现与开发决策"第 4、6 条。
- 验证：新增 3 个用例。`test_evicted_traced_notice_releases_its_delivery_count` 使用真实的 `TraceOperation`，修复前投递计数停在 2；`test_drain_time_limit_applies_to_every_frame` 在修复前会在时限之后仍发出这一轮的最终回答；`test_evicted_notices_are_handed_to_the_caller` 固定回调只收到被淘汰的提示及其顺序。`tests/unit_tests/channel`、`tests/unit_tests/routing` 和四个 Web 追踪、路由、生命周期测试文件合计 1047 通过，1 跳过。`tests/unit_tests` 全量 8785 通过，17 跳过，1 失败。失败的是 `tests/unit_tests/extensions/test_agentos_auth_revocation_service.py::test_a_stuck_revoke_during_the_snapshot_pauses_the_subscription`，属于 AgentOS 授权撤销订阅模块，本次没有改动它依赖的代码。单独运行这个文件各 10 次，带本次改动的代码没有失败，未改动的提交 `3b95a518f` 失败 1 次；此前带本次改动的代码另有 1 次整文件运行失败，同一个用例单独运行 5 次都通过。按此判断它是原有的时序偶发，本次没有处理。

### 2026-12-17 按 d-0771 对 !964 的检视意见处理注销后到达的帧、没有发出的帧和私有常量

- 原结论与适用范围：`WsOutboundBuffer.admit` 只在连接已经停止接纳（已有过载原因）时才拒收帧。连接注销只发出退出请求，不设置停止原因，之后到达的帧仍会通过预算检查进入缓冲。写入在一轮中途停止时（排空时间用完，或某一帧发送超时、发送失败），这一轮里已经取出但还没有发送的帧不释放追踪投递计数，并被 `finish_round()` 计入 `taken_events`。`WebChannel` 从 `base_ws_channel` 导入 `_SEND_TIMEOUT_SECONDS`、`_WRITE_EXIT`、`_WRITE_FRAME_DROPPED` 三个私有常量。
- 新证据与原因：检视人 d-0771 指出三处问题。注销后仍被接纳的帧与 `AdmitResult.CLOSED` 的含义不符。`_coalesce` 会把不能合并的下一个候选帧一并取进这一轮；上一轮加入"剩余排空时间用完即停止发送"之后，这个帧可能没有被发送，它的追踪只能等写入协程退出时记为 `writer_stopped`，并且被算作已取走。子类模块不应导入基类模块的私有常量。
- 最终变化：退出请求一经发出，`admit` 一律返回 `CLOSED`；`WebChannel` 对这类帧以 `connection_closed` 释放追踪投递计数，连接正常注销不记过载告警。写入在一轮中途停止时，没有发出的帧按停止原因（`drain_timeout`、`send_timeout`、`send_failed`、`connection_closed`）释放追踪投递计数，并计入新增的 `unsent_events`，不再计入 `taken_events`。关闭汇总里的 `unsent_events` 现在是"已接纳但从未发出"的帧数，包括还在队列里的和已经取进一轮但没有发出的；发送超时的那一帧计入 `taken_events`。四个常量改为公开名字 `SEND_TIMEOUT_SECONDS`、`WRITE_CONTINUE`、`WRITE_FRAME_DROPPED`、`WRITE_EXIT`，它们都是本次改动引入的，没有其他使用方。
- 旧结论的效力：上述三处已被替代。仍在队列里、没有被取进任何一轮的帧保持原有做法，由写入协程退出时的 `_finish_ws_traces` 记为 `writer_stopped`，与旧队列路径一致。
- 影响与同步：没有接口变化，用户文档不需要修改。
- 验证：新增 5 个用例。`test_exit_request_ends_admission_even_without_an_overload` 和 `test_frame_arriving_after_the_exit_request_is_refused` 在修复前分别返回 `ADMITTED` 和把帧放进队列；`test_unsent_trailing_frame_is_settled_when_the_drain_time_runs_out` 在修复前把没有发出的那一帧记为 `writer_stopped`；`test_unsent_trailing_frame_counts_as_unsent_when_a_frame_times_out` 和 `test_unsent_frames_of_a_round_are_counted_apart_from_the_taken_ones` 固定未发送帧与已取走帧分开计数，前者在编写时发现并促成修正了一处计数错误：没有追踪的帧未被计入未发送数。`tests/unit_tests/channel`、`tests/unit_tests/routing` 和四个 Web 追踪、路由、生命周期测试文件合计 1052 通过，1 跳过。`tests/unit_tests` 全量 8790 通过，17 跳过，1 失败，失败的仍是上面提到的授权撤销订阅用例，失败方式相同，本次没有处理。
