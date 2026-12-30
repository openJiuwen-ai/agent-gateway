---
id: S_01_processing-status-dedup
title: 出站状态帧去重规约
type: S
author: liangfuqi
author_email: liangfuqi1@h-partners.com
modules: [message_handler, common, channel_manager]
files:
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/common/revision_watermark.py
  - agent_gateway/channel_manager/im_platforms/message_dedup.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
---

# 出站状态帧去重规约

## 元信息

| 项 | 值 |
| --- | --- |
| 类型 | spec |
| 编号 / slug | S_01 / processing-status-dedup |
| 关联模块 | `message_handler`（主责）、`common`（原语）、`channel_manager`（消费方） |
| 最近一次修订日期 | 2026-12-30 |
| 关联 feature | [飞书卡片收尾](../../features/F_20261230_1148_feishu-card-finalization.md)（§4.4） |
| 设计依据 | [D-20261217-0115-processing-status-dedup](../../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |

本规约定义网关出站口对版本化状态帧的去重契约：哪些帧参与、按什么主键比较、什么时候推进水位、以及重复帧的处置。适用于全部下行路径（流式 chunk、server_push、cron nowait、自产状态帧）。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** `publish_robot_messages()` / `publish_robot_messages_nowait()` 入队前的状态帧准入判定；`_process_stream_impl` 收尾补发判定的统计口径；飞书渠道终态回落抑制。
- **本规约不管：** Web 前端的 revision 单调门与 `trace.updated` 的 revision 校验（各自维护）；上游 `after_revision` 回放游标（AgentServer 侧）；入站消息 ID 去重（同一 `MessageDeduplicator`，不同用途）。

### 1.2 术语与适用条件

- **会话投影 revision：** 帧上 `runtime_state_revision` 字段（别名 `revision`），由 AgentServer `execution_state.py` 按 `(old or 0) + 1` 分配。**会跳号，也可能多条帧同值**（同 `(state, reason)` 重复提交返回旧投影、不递增），因此只能比较大小，不能假设连续。
- **权威终态：** payload 中 `is_processing is False` 且 `is_complete is True` 的帧。
- **裸 false：** `is_processing is False` 但 `is_complete` 不为 `True`，表示「单个执行结束」。
- **投递作用域：** 帧的 `app_id`，缺失时回退 `channel_id`，都缺失取空串；`metadata["delivery_scope"]` 非空时追加为 `"<app 作用域>\0<delivery_scope>"`。
- **适用条件：** 仅 `chat.processing_status` 与 `runtime.snapshot` 两类事件参与；且**只投给 Web 消费方**的帧不参与（`channel_id == "web"` 且 `metadata` 无 `fan_out_targets`）。Web 客户端自带 revision 单调门，上游 Front 的恢复回放只对 `channel_id == "web"` 触发，网关若在入队前吞掉同 revision 回放帧会堵死恢复通道。带 `fan_out_targets` 的团队广播还会投给 IM 等追加型渠道，仍走网关裁决。二者共用同一投影 revision 空间（Supervisor 忙碌时把事件名发成 `runtime.snapshot`），因此同表比较是安全的。

## 2. 数据结构与事实归属

| 对象 | 含义与作用域 | 事实权威 / 持有者 | 修改入口 |
| --- | --- | --- | --- |
| 状态帧 revision 水位 | `(事件类型, session_id, 投递作用域)` → 已发布的最高 revision；进程内存 | `MessageHandler._status_frame_watermark`（`RevisionWatermark`，容量 1024，LRU 淘汰） | 放行带合法 revision 的状态帧时推进；`stop_forwarding()` 清空 |
| 权威终态登记 | `(session_id, request_id, 投递作用域)` → 已入队；进程内存 | `MessageHandler._status_terminal_requests`（`MessageDeduplicator`，容量 1000，FIFO 淘汰） | 放行权威终态时写入；同 key 的有效忙态放行时 `forget()`；`stop_forwarding()` 清空；不按 request 结束清理 |
| push 终态标记 | `request_id` 集合，该流的权威终态已由 server_push 路径发布 | `MessageHandler._push_terminal_streams`（`set[str]`） | `_note_push_processing_terminal()` 写入（仅 `is_complete is True` 且非 `awaiting_user_input`）；`_pop_stream_tracking()` 与 `stop_forwarding()` 清除 |
| 飞书终态标记 | `(msg.id, receive_id, id_type[, rid])` → 该投递目标该轮的终态已成功渲染 | `FeishuChannel._status_terminals`（`MessageDeduplicator`） | 按 §4.4 确认成功后 `remember()`；该轮重新变忙并**成功打开新卡片会话**时 `forget()`；`stop()` 清空 |

四者都是进程内投影，**不是** 上游 `projection.revision` 的权威来源，重启后同时失效。

## 3. 不变量

1. **I-1 非白名单直通：** 事件类型不在 `_STATUS_FRAME_EVENTS` 内的帧一律放行，且不读写任何去重表。
2. **I-2 缺失放行且不推进：** revision 缺失或非法（bool、负数、非整值 float、字符串、其它类型）时放行，且不推进水位。它无法证明自己比水位新，推进反而会挡住后续真实帧。
3. **I-3 严格单调：** 同一主键上 `revision <= 已发布水位` 即丢弃。
4. **I-4 主键含投递作用域：** 同一 session 会 fan-out 到多个渠道 / 多个飞书 app，也会同时投给会话主链路与 `delivery_scope=session_live` 旁路订阅，先到的不能挡后到的。
5. **I-5 裸 false 不参与终态去重：** team 并行成员各自结束都会发一条，去重会提前改变 Web 的 busy 映射与 `_maybe_release_team_busy_affinity()` 的既定口径。
6. **I-6 终态主键只认 payload 的 `request_id`：** 不用 `msg.id` 兜底。cron 收尾补帧（`scheduler.py` 的 `cron-status-<run_id>`）没有 `request_id`，纳入去重会改变既有语义。
7. **I-7 水位只由已实际发布的帧推进：** 不按 `session.get_metadata` 的快照 revision 推进——快照是独立 unary 请求，与在飞终态交叉时会把同一 revision 的真实终态永久吞掉。
8. **I-8 判定失败按放行：** 判定体内部任何异常都退回纯透传并留 `warning`，绝不静默吞帧。
9. **I-9 push 终态标记与 `_stream_processing_finished` 分离：** 后者由 `publish_stream_chunk()` 对任何 `is_processing=False` 写入（含挂在本次请求上的外部专家终态），不能当作「本流自己的完成证据」。`push_terminal_published` 只登记权威终态。
10. **I-10 同 request 重新变忙撤销终态登记：** 同一 `request_id` 跨轮复用（Worker 持久执行、pause→resume、team 常驻流）时，上一轮终态已登记、新一轮先发 `is_processing=True`；放行有效忙态时 `forget()` 对应终态键，新的终态照常放行。
11. **I-11 Web-only 帧绕过：** 仅投给 Web 消费方（`channel_id == "web"` 且无 `fan_out_targets`）的状态帧不做任何去重判定。持有进程级水位会吞掉 Front `replay_committed_state` 的同 revision 回放与 `WebStatusRecovery._relay_idle` 的恢复帧。
12. **I-12 飞书终态标记成功后写入：** 标记只在 `_finalize_cardkit_session()` 返回 True 后 `remember()`；`session is None` 或 `CardKitError` 返回 False 时不写（失败的重试仍可 finalize），且 `forget()` 只在 `is_processing=True` 且成功打开新卡片会话时执行，避免同轮迟到 true 清掉已渲染标记；标记键在 `(msg.id, receive_id, id_type)` 之外带 payload 的轮次 `rid`。

## 4. 接口契约

### 4.1 共通规则

- 判定发生在 `publish_robot_messages*` 入队前；这是全部下行路径的唯一汇合点。`publish_robot_messages()` 在 Outbound Pipeline 之后判定，`publish_robot_messages_nowait()` 在入口判定。
- 被拒时函数直接返回，**不** 入队、不附加 derived owner、不登记 trace。`publish_robot_messages()` 沿用既有 `bool` 契约：`False` 表示未入队（`should_publish()` 拒绝或状态帧被去重），`True` 表示已入队；`publish_robot_messages_nowait()` 返回 `None`。流和 Push 路径仅在入队后登记完成状态。另一个检查返回值的调用点是 `_send_interrupt_result_notification()`，其 `chat.interrupt_result` 不在 `_STATUS_FRAME_EVENTS` 内，不会因去重进入 HTTP 回执分支。
- 判定不产生可见副作用；被拒只留 `debug` 日志。

### 4.2 状态帧准入

- **入口与形态：** `MessageHandler._admit_status_frame(msg) -> bool`，同步，`True` 表示放行。
- **输入：** 出站 `Message`。`payload` 通过 `getattr` 读取，非 dict 或缺 `payload` 属性的帧视为非状态帧放行（出站帧构造方包含 `SimpleNamespace` 等）。
- **读数顺序：** `payload["runtime_state_revision"]` → `payload["revision"]`（裸名别名）→ `metadata["runtime_state_revision"]`（wire 副本）。**不读** `goal_revision`——它是 Goal 的代际令牌，混入会永久误挡同会话其它帧。
- **成功结果：** 放行并推进水位；权威终态额外登记。

| 错误 / 边界条件 | 判定位置与时机 | 对外结果 | 状态与副作用 |
| --- | --- | --- | --- |
| `revision` 为 `True` / `-1` / `1.5` / `"5"` / `None` | 归一化（`normalize_revision`） | 视为缺失，放行 | 不推进水位 |
| `revision` 为 `3.0` | 归一化 | 归一为 `3` | 正常比较 |
| 同主键 `revision` 不高于水位 | 水位比较 | 丢弃 | 水位不变 |
| 同 `(session, request, 作用域)` 的权威终态第二次到达 | 终态表 | 丢弃 | 表不变 |
| 同 `(session, request, 作用域)` 的有效忙态放行 | 终态表 | 正常放行 | `forget(terminal_key)` |
| `channel_id == "web"` 且无 `fan_out_targets` | 白名单之后直接放行 | 放行 | 不读不写任何去重表 |
| 判定体内抛异常 | `try` 包裹整个判定体 | 放行 + `warning` | 可能部分推进 |

同一持久请求可服务多轮。只有同键、带有效版本且通过水位校验的 `chat.processing_status` 真值忙态才撤销旧终态；`live_replay=true` 或 `runtime_event.replayed=true`、缺少显式请求 ID、快照均不撤销。保留版本水位。兼容例外：从未建立版本水位的投递分区允许无版本实时忙态续跑。

### 4.3 流收尾补发判定

主投递的有效忙态同时清除匹配流上轮的 Push、流主终态和后台完成记录。被拒绝入队的结束帧不登记完成。`_owner_terminal_streams` 只记录归属本流的结束帧，不能用外部专家的结束状态代替。

`_process_stream_impl` 的 finally 中，`already_terminal = has_processing_status_false or push_terminal_published`，`_will_broadcast` 与最终补发守卫都用它。

- `push_terminal_published` 必须在 `_pop_stream_tracking_and_broadcast([rid])` **之前**快照：`_pop_stream_tracking()` 会 discard 该标记，晚读恒为假。
- `_note_push_processing_terminal(request_id, payload)` 仅在 payload 是 dict、`event_type == "chat.processing_status"`、`is_processing is False`、`is_complete is True`、`awaiting_user_input is not True`、且 `request_id` 仍在 `_stream_tasks` 中时写入——与 `_maybe_release_team_busy_affinity()` / `owner_round_terminal` 的「权威终态」口径一致；裸 false（单个执行结束）与暂停帧不是本流终态，登记会吞掉 finally 本该补发的收尾 false。Supervisor 恢复帧的 `request_id` 实为 `execution_id`，无条件当流 rid 会误挡真正流的补发判定。

### 4.4 飞书终态回落抑制

- **入口与形态：** `FeishuChannel._handle_cardkit_streaming_event()` 的 `chat.processing_status` 分支。
- **主键：** 基础为 `f"{msg.id}\0{receive_id}\0{id_type}"`（与 CardKit 会话 key 同构）；payload 带轮次 `rid` 时追加 `\0<rid>`。
- **重复终态：** 已登记则直接返回 `True`，不回落 `"[状态] 已完成"`、不发送消息。
- **登记时机：** 只在 `_finalize_cardkit_session()` 返回 True 且同键没有新卡片会话时 `remember()`。旧卡片的迟到收尾不得删除新会话或替它登记成功。无会话、写入或关闭失败、投递等待被取消时不登记；失败后即使退出了流式状态，也不代表正文渲染成功。
- **撤销：** 仅当 `is_processing is True` 且 `_start_cardkit_session()` 成功（同一 request 确实重新变忙并打开了新卡片会话）时 `forget()` 该轮标记。同轮迟到的 true、或上一轮不同 `rid` 的 true 都不会撤销当前轮的已渲染标记。
- 不建第二套 revision 水位：网关与渠道同进程、同时失效，不构成故障域隔离；真正的第三道防线是上游 `after_revision` 回放游标。

## 5. 状态与生命周期

| 数据 | 创建 | 更新 | 释放 |
| --- | --- | --- | --- |
| revision 水位 | 首个带合法 revision 的状态帧 | 每次放行且 revision 合法 | 容量 LRU 淘汰；`stop_forwarding()` 清空 |
| 权威终态登记 | 首个放行的权威终态 | 同上；同 key 的有效忙态放行时撤销 | 容量 FIFO 淘汰；`stop_forwarding()` 清空；不按 request 结束清理（迟到的重复终态仍应被挡） |
| push 终态标记 | server_push 发布流权威终态 | 同一 rid 重复写入无变化 | `_pop_stream_tracking(rid)`；`stop_forwarding()` |
| 飞书终态标记 | 满足 §4.4 登记条件 | 该轮重新变忙并成功打开新会话时撤销 | 容量 FIFO 淘汰；`stop()` 清空 |

两张表都在 `MessageHandler.__init__` 里创建。判定路径不做事先的存在性兜底——用 `object.__new__` 绕过 `__init__` 的测试必须自行建表，缺表即失败。

## 6. 适用限制与兼容性

- **当前限制：** 水位为进程内存态，重启后清空——重启后首帧若恰为历史回放帧，会被当作基线接受并渲染一次（上游回放游标已大幅削减这类帧）。缺 revision 的重复 true 帧不去重，它们不带来可见新信息，飞书侧由卡片 key 天然幂等。
- **已知风险：** 某 session 的 revision 若回退（会话文件被删或迁移），水位会高于新帧并持续误挡。上线后观察 dropped 日志；必要时再加「水位远高于当前帧则重置」的保守规则，当前未实现。
- **兼容边界：** 不改 E2A 协议、不改 `southbound/contracts.py`、不改其它 IM 渠道。cron `live_bus` 的 `cron-status-*` 帧行为不变（无 `request_id`，不参与终态去重）。

## 7. 关联规约与验证索引

### 7.1 关联规约

- [AG-UI HTTP 入口规约](../ag_ui/S_01_http_ingress.md)：无交集。
- 用户文档：[gateway-web-api.md](../../../../docs/zh/reference/gateway-web-api.md) §4.9.2、§4.9.8。

### 7.2 验证索引

| 条款 / 接口 | 检查入口 |
| --- | --- |
| I-1、I-3、I-4、I-5、I-6 | `tests/unit_tests/gateway/test_message_handler_processing_status.py` |
| I-2、读数顺序、`goal_revision` 排除 | `tests/unit_tests/common/test_revision_watermark.py` |
| §4.3 收尾补发 | `tests/unit_tests/gateway/test_issue_5448_zombie_stream_terminal_frame.py`、`test_message_handler_stream_cancel.py`、`test_stream_round_terminal.py` |
| §4.4 飞书回落抑制 | `tests/unit_tests/channel/test_feishu_duplicate_terminal.py` |
