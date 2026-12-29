---
id: B_20261217_0823_duplicate-processing-status
title: 飞书单轮出现重复「处理中 / 已完成」状态消息
type: B
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules: [message_handler, channel_manager, common]
files:
  - agent_gateway/common/revision_watermark.py
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/im_platforms/message_dedup.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/common/test_revision_watermark.py
  - tests/unit_tests/gateway/test_message_handler_processing_status.py
  - tests/unit_tests/channel/test_feishu_duplicate_terminal.py
designs: [D-20261217-0115-processing-status-dedup]
design_note: null
---

# 飞书单轮出现重复「处理中 / 已完成」状态消息修复记录

## 现象与影响

飞书渠道单轮对话会连续出现多条「[状态] 处理中」与「[状态] 已完成」。同一轮次的消息条数不固定，重连回放、连续多轮、以及 Web 与飞书双挂时更容易复现。Web 前端不出现可见异常——它用 revision 单调门丢弃旧帧，屏幕上没有变化。

影响面是**追加型消费方**：任何把每条 `chat.processing_status` 渲染成一条独立消息的渠道（飞书卡片回落路径即其一）。网关出站队列里本来就存在重复帧，只是 Web 侧看不见。

## 关联设计与当前契约

方案见 `D-20261217-0115-processing-status-dedup`。当前有效契约沉淀在 `specs/message_handler/S_01_processing-status-dedup.md`。

上游契约：会话投影 revision 由 jiuwenswarm `execution_state.py` 分配（`(old or 0) + 1`，同 `(state, reason)` 重复提交时返回旧投影、不递增），因此会跳号、也可能多条帧同值；Goal 的 `goal_revision` 是代际令牌，与它不共用递增方案。

## 根因与修复决策

三股独立输入叠加，各自需要不同处置：

1. **上游重发同一状态。** Front / Worker / Supervisor 三条生产者路径都会把同一个会话投影 revision 附在状态帧上重发。各自的上游幂等门（Worker 的进程内 `_published_state_revisions`、Front 的 `after_revision` 回放游标）只在本侧生效，网关此前是纯透传。
2. **网关 finally 误补发。** `_process_stream_impl` 的补发判定只看局部变量 `has_processing_status_false`，而它只在流式 chunk 路径置位；server_push 路径下发的终态不被统计，流结束仍会再补一条。
3. **飞书回落。** 重复终态帧找不到已 finalize 的卡片会话（`_cardkit_sessions` 已被上一次 finalize 的 `finally` 弹掉），回落到 `"[状态] 已完成"` 文本并真的发一条；此时 `_stream_text_buffers` 也已弹空，兜不住。

修复决策：

- **第 1 类**：在唯一汇合点 `publish_robot_messages()` / `publish_robot_messages_nowait()` 入队前做 revision 单调门 + 权威终态去重，抽成与事件类型无关的原语 `common/revision_watermark.py`。放在各调用点会漏——自产帧、流式 chunk、server_push、cron nowait 四类入口分散。
- **第 2 类**：新增 `_push_terminal_streams`，只由 server_push 路径写入；finally 在 `_pop_stream_tracking_and_broadcast()` **之前**快照。
- **第 3 类**：飞书侧按 `(msg.id, 投递目标)` 登记「终态已渲染」，第二次起直接返回，不回落、不发送。同一 key 再收到 `is_processing=True`（续跑、补问让 request 重新变忙）时撤销标记，新终态照常渲染。为此给既有 `MessageDeduplicator` 补 `forget()`（撤销单条）与 `clear()`（停机清空）两个方法——它原来只有「记录并判重」，没有撤销语义，而终态标记是**可逆事实**。
- **判定入口的防御**：`_admit_status_frame` 用 `getattr(msg, "payload", None)` 取帧体，缺属性或非 dict 直接按非状态帧放行，且这一步在 `try` 之外也能安全返回。出站帧构造方包含 `SimpleNamespace` 等桩对象，判定不得因为读不到字段而抛错。

拒绝的备选：

- **复用既有的 `_stream_processing_finished` 作为「本流完成证据」**：它由 `publish_stream_chunk()` 对**任何** `is_processing=False` 写入，包括挂在本次请求上的外部专家终态，证明不了「本流自己的完成」。直接复用会吞掉本该补发的收尾 false，`test_expert_terminal_cannot_swallow_owner_cleanup_or_block_it` 与 `test_expert_stream_lifecycle_preserves_request_and_team_route[other_team]` 会立刻失败（已实测）。
- **给飞书再建一套 revision 水印**：网关与渠道同进程、同时失效，不构成故障域隔离；渠道侧水印还需按投递目标分区、设容量与 TTL，成本高于收益。真正的第三道防线是上游的 `after_revision` 回放游标。
- **把既有三处同类判定（`web/lifecycle_handlers.py`、`web/web_connect.py`、`message_handler.py` 的 `trace.updated` 校验）一起迁移到新原语**：它们的 key 语义与副作用（投递记账、合并节流、仅校验）各不相同，迁移属独立重构，与本次缺陷无因果关系。
- **飞书侧与网关侧共用同一张终态表**：两侧的生命周期与撤销语义不同——网关登记的是「已入队」，不可撤销；飞书登记的是「已渲染」，request 重新变忙时必须撤销。共用一张表会让网关的不可逆登记被渠道侧的撤销操作污染。

## 移植到 develop 的适配

本记录同时作为 `release/0.1.2` → `develop` 的移植说明。源提交为 release 分支的 `35485a65`，落实方式是**适配移植**而非原样 cherry-pick：develop 已长期分叉，三处需要按 develop 的既有实现重新对齐。

1. **`_is_failed_chunk` 已上游化。** 源分支在 `message_handler.py` 里自带一个 `_is_failed_chunk`，develop 已把它收敛为 `common/client/agent_client.py::is_failed_agent_chunk` 并由 `_process_stream_impl` 调用，且覆盖 `runtime.error`。移植时删掉源提交带入的重复定义，保留 develop 的调用点。
2. **收尾补发判定要与 develop 的 Web 恢复逻辑共存。** 源提交把 `_will_broadcast` 拆成 `already_terminal` + `session_blocks_processing_false` 两个局部量，develop 当时已改写为内联条件并新增 `_web_status`。移植取两者并集：保留 develop 的 `_web_status.observe(...)` 调用与内联 `_session_has_streams_blocking_processing_false` 守卫，只引入 `push_terminal_published` 与 `already_terminal`。
3. **投递作用域要多一维。** develop 新增了 `delivery_scope=session_live` 旁路订阅（`web_status_recovery._relay_idle()` 会把同一 revision 的终态同时投给会话主链路与该旁路）。若作用域仍只取 `app_id`，先到的一条会挡掉后到的一条，`test_web_busy_recovers_only_newer_agent_idle` 实测失败。移植后作用域为 `app_id`（回退 `channel_id`），`metadata.delivery_scope` 非空时追加一段。
4. **飞书入站去重已迁走。** develop 把 `_message_deduplicator` 换成了 `inbound_pipeline.InboundAdmission`；源提交新增的 `_status_terminals` 是出站终态标记，仍用 `MessageDeduplicator`，移植时补回该 import。

## 回归证据与适用范围

候选版本：`fix/feishu-duplicate-processing-status` 工作区。环境：Windows 11 + 仓库自带 `.venv`（Python 3.11）。

- 新增单测：`tests/unit_tests/common/test_revision_watermark.py`（归一化、单调放行、跳号、缺失放行、key 隔离、容量 LRU 淘汰、`read_revision` 读数优先级与 `goal_revision` 排除）、`tests/unit_tests/gateway/test_message_handler_processing_status.py`（18 条，覆盖 V-1~V-5、投递作用域隔离、cron 收尾补帧、nowait 入口、`_note_push_processing_terminal` 的流归属判定）、`tests/unit_tests/channel/test_feishu_duplicate_terminal.py`（V-7）。
- 无既有测试需要改动：`_admit_status_frame` 入口用 `getattr(msg, "payload", None)` 取帧体，缺属性或非 dict 按非状态帧放行。`tests/unit_tests/channel/test_web_busy_backpressure.py` 里 `SimpleNamespace(id="res-2")` 这类没有 `payload` 的桩对象因此仍是纯透传，测试保持原样。
- 聚焦回归套件（stream_cancel / processing_status / cron_push / mode / awaiting_completion / evolution / rewind / issue_5448 / cron_scheduler / feishu_streaming_card / non_stream_team / dingtalk_cron / heartbeat / feishu_duplicate_terminal / feishu_telemetry / im_message_deduplicator / web_channel_organization_processing / revision_watermark）：**840 passed, 20 failed**。20 条失败全部是同一句 `ModuleNotFoundError: No module named 'openjiuwen.core.events'`（`extensions_v2/assembly.py:18` 的 import 链），集中在 `test_web_mode_forwarding.py`、`test_web_channel_mode_type_validation.py`、`test_web_busy_backpressure.py::test_web_channel_reject_inbound_sends_busy_response`——都经由 `web_connect._apply_gateway_response` 触发 `extensions_v2` 导入，与本次改动的四个文件无调用关系，属本机 venv 安装的 `openjiuwen` 版本缺模块导致的环境既有失败。
- `tests/unit_tests/channel` 另有 130 条同类失败，`tests/unit_tests/gateway` 若干模块 collection error（`cannot import name 'with_reserve_columns' from openjiuwen_runtime.foundation.db.table_def`），同为环境既有：`git stash` 对拍后干净树与脏树失败集合一致。

未验证范围：真机飞书（V-9）。需要单轮、重连回放、连续三轮、Web 与飞书双挂四种场景各确认「每轮 1 条处理中 + 1 条已完成」。上线后若某 session 的 revision 回退（会话文件被删或迁移），水位会高于新帧并持续误挡——观察 dropped 日志，必要时再加「水位远高于当前帧则重置」的保守规则。

## 防错模式与资料同步

- **可复用模式**：「同一事实的多条证据不能共用一张表」。`_stream_processing_finished` 的写入方比读者宽，读者一旦把它当成本流完成证据就会误吞。新增 `_push_terminal_streams` 让写入方与语义一一对应，是本仓「证据表按写入方收窄」的一个实例。
- **可复用模式**：去重主键必须包含投递作用域。同一 session 会 fan-out 到多渠道 / 多 app，也会同时投给会话主链路与 `delivery_scope=session_live` 旁路，先到的不能挡后到的。
- 已同步：`docs/zh/reference/gateway-web-api.md` §4.9.2「全量透传」补充去重例外，新增 §4.9.8 状态帧出站去重；`specs/message_handler/S_01_processing-status-dedup.md` 记录去重主键、读数顺序、缺失放行、裸 false 不参与、水印推进时机。

## 检视意见修订（2026-12-19）

处理 PR !979 检视意见时发现 4 条实质问题并已修复（2 条部分为文档对齐）：

1. **终态登记不撤销**（211332570）：同一 `request_id` 在 Worker 持久执行、pause→resume、team 常驻流跨轮复用时，上一轮权威终态登记后新一轮先发 `is_processing=True`，随后新一轮终态被误判重复吞掉。修复：`_admit_status_frame()` 放行同一 `(session_id, request_id, app_scope)` 的 `is_processing=True` 帧时 `forget(terminal_key)`；更新 spec I-10。
2. **push 终态登记口径过宽**（211332571）：`_note_push_processing_terminal()` 仅看 `is_processing is False`，把裸 false / `awaiting_user_input=True` 暂停帧也记为本流终态，吞掉 finally 收尾补发 false。修复：对齐 `owner_round_terminal`/`_maybe_release_team_busy_affinity` 口径，要求 `is_complete is True` 且 `awaiting_user_input is not True`；更新 spec §4.3。
3. **水位吞掉 Web 重放/恢复帧**（211564955，部分成立）：Front `replay_committed_state` 只对 `channel_id=web` 回放且会进网关 server_push 路径；`WebStatusRecovery._relay_idle` 的恢复帧也可被同主键更高水位挡住。修复：仅投给 Web 消费方（`channel_id=web` 且无 `fan_out_targets`）的状态帧整体绕过 `_admit_status_frame()`，Web 客户端自身已有 revision 单调门；带 `fan_out_targets` 的团队广播仍走网关去重（追加型 IM 渠道需要）。更新 spec I-11 与用户文档 §4.9.2/§4.9.8。
4. **飞书终态标记先记账后 finalize**（211567618）：`is_duplicate()` 在 `_finalize_cardkit_session()` 前消耗标记，session 缺失 / `CardKitError` 返回 False 后重试终态被吞；且任意 `is_processing=True` 即 `forget`，迟到 true 会清掉已渲染标记。修复：`MessageDeduplicator` 增加 `remember()`/`contains()`；飞书只在 finalize 返回 True 后 `remember(terminal_key)`，且仅在 `is_processing=True` 且成功打开新卡片会话时 `forget()`；标记键带上 payload 的轮次 `rid`。更新 spec I-12/§4.4 与测试。
5. **返回值与 busy 映射**（211575802，部分成立）：`publish_robot_messages()` 沿用既有 `bool` 契约（`False`=未入队），规约「保持 None」不准确，已改 spec §4.1；唯一依赖返回值的 `_send_interrupt_result_notification` 只发 `chat.interrupt_result` 不会走白名单去重；`_session_busy` 不因丢帧残留旧值（去重只丢同 key 旧 revision / 重复终态，同 revision `is_processing` 唯一）。

修订后测试：`test_revision_watermark.py`、`test_message_handler_processing_status.py`、`test_feishu_duplicate_terminal.py`、`test_im_message_deduplicator.py` 59 passed；`test_message_handler_stream_cancel.py` 129 passed；`test_cron_scheduler.py` 198 passed；`test_issue_5448_zombie_stream_terminal_frame.py` 37 passed / 4 failed（环境既有 `ModuleNotFoundError: No module named 'openjiuwen.core.events'`，与本次改动无关）。

## 遗留与后续

- 设计文档仍为 `status: draft`、`reviewers: []`，留在 `designs/proposals/`；待评审确认后按生命周期移入 `designs/active/`。
- 缺 revision 的重复 true 帧不在网关去重；它们不带来可见新信息，飞书侧由卡片 key 天然幂等。
- 不改 cron `live_bus` 的 `cron-status-*` 帧行为；该类帧 payload 无 `request_id`，不参与终态去重（已由 `test_frames_without_request_id_skip_terminal_dedup` 固定）。
