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
| 最近一次修订日期 | 2026-12-21 |
| 关联 feature | — |
| 设计依据 | [D-20261217-0115-processing-status-dedup](../../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |

本规约定义网关出站口对版本化状态帧的去重契约：哪些帧参与、按什么主键比较、什么时候推进水位、以及重复帧的处置。适用于全部下行路径（流式 chunk、server_push、cron nowait、自产状态帧）。

## 1. 范围、术语与适用条件

### 1.1 责任范围

- **本规约管：** `publish_robot_messages()` / `publish_robot_messages_nowait()` 入队前的状态帧准入判定；`_process_stream_impl` 收尾补发判定的统计口径；飞书渠道终态回落抑制。
- **本规约不管：** Web 前端的 revision 单调门与 `trace.updated` 的 revision 校验（各自维护）；上游 `after_revision` 回放游标（AgentServer 侧）；入站消息 ID 去重（同一 `MessageDeduplicator`，不同用途）。

### 1.2 术语与适用条件

- **会话投影 revision：** 帧上 `runtime_state_revision` 字段（别名 `revision`），由 AgentServer `execution_state.py` 按 `(old or 0) + 1` 分配。**会跳号，也可能多条帧同值**（同 `(state, reason)` 重复提交返回旧投影、不递增），因此只能比较大小，不能假设连续。
- **权威终态：** payload 中 `is_processing is False` 且 `is_complete is True` 的帧。Web 的 `chat.processing_status` 还需有效 revision，缺少有效版本时按轮次通知处理。
- **裸 false：** `is_processing is False` 但 `is_complete` 不为 `True`，表示「单个执行结束」。
- **投递作用域：** 帧的 `app_id`，缺失时回退 `channel_id`，都缺失取空串。
- **适用条件：** 仅 `chat.processing_status` 与 `runtime.snapshot` 两类事件参与。二者共用同一投影 revision 空间（Supervisor 忙碌时把事件名发成 `runtime.snapshot`），因此同表比较是安全的。

## 2. 数据结构与事实归属

| 对象 | 含义与作用域 | 事实权威 / 持有者 | 修改入口 |
| --- | --- | --- | --- |
| 状态帧 revision 水位 | `(事件类型, session_id, 投递作用域)` → 已发布的最高 revision；进程内存 | `MessageHandler._status_frame_watermark`（`RevisionWatermark`，容量 1024，LRU 淘汰） | 放行带合法 revision 的状态帧时推进；`stop_forwarding()` 清空 |
| 终态登记 | `(session_id, request_id, 投递作用域)` → 临时或已确认 | `MessageHandler._status_terminal_requests`（`MessageDeduplicator`，容量 1000，FIFO 淘汰） | Web 无版本轮次通知临时登记，权威终态确认。同键有效忙态撤销，`stop_forwarding()` 清空 |
| push 终态标记 | `request_id` 集合，该流的终态已由 server_push 路径发布 | `MessageHandler._push_terminal_streams`（`set[str]`） | `_note_push_processing_terminal()` 写入；`_pop_stream_tracking()` 与 `stop_forwarding()` 清除 |
| 飞书终态标记 | `(msg.id, receive_id, id_type)` → 该投递目标的终态已渲染 | `FeishuChannel._status_terminals`（`MessageDeduplicator`） | 渲染终态时写入；同 key 重新变忙时 `forget()`；`stop()` 清空 |

四者都是进程内投影，**不是** 上游 `projection.revision` 的权威来源，重启后同时失效。

## 3. 不变量

1. **I-1 非白名单直通：** 事件类型不在 `_STATUS_FRAME_EVENTS` 内的帧一律放行，且不读写任何去重表。
2. **I-2 缺失放行且不推进：** revision 缺失或非法（bool、负数、非整值 float、字符串、其它类型）时放行，且不推进水位。它无法证明自己比水位新，推进反而会挡住后续真实帧。
3. **I-3 严格单调：** 同一主键上 `revision <= 已发布水位` 即丢弃。
4. **I-4 主键含投递作用域：** 同一 session 会 fan-out 到多个渠道 / 多个飞书 app，先到的不能挡后到的。
5. **I-5 裸 false 不参与终态去重：** team 并行成员各自结束都会发一条，去重会提前改变 Web 的 busy 映射与 `_maybe_release_team_busy_affinity()` 的既定口径。
6. **I-6 终态主键只认 payload 的 `request_id`：** 不用 `msg.id` 兜底。cron 收尾补帧（`scheduler.py` 的 `cron-status-<run_id>`）没有 `request_id`，纳入去重会改变既有语义。
7. **I-7 水位只由已实际发布的帧推进：** 不按 `session.get_metadata` 的快照 revision 推进——快照是独立 unary 请求，与在飞终态交叉时会把同一 revision 的真实终态永久吞掉。
8. **I-8 判定失败按放行：** 判定体内部任何异常都退回纯透传并留 `warning`，绝不静默吞帧。
9. **I-9 push 终态标记与 `_stream_processing_finished` 分离：** 后者由 `publish_stream_chunk()` 对任何 `is_processing=False` 写入（含挂在本次请求上的外部专家终态），不能当作「本流自己的完成证据」。
10. **I-10 Web 轮次通知不能挡住会话结束状态。** 同一轮先到的无版本通知只能挡住重复通知。权威终态通过后，两种重复帧都要拦截。见 [Web 斜杠命令复现记录](../../bugfix/message_handler/B_20261221_1700_web-unversioned-terminal.md)。

## 4. 接口契约

### 4.1 共通规则

- 判定发生在 `publish_robot_messages*` 入队前；这是全部下行路径的唯一汇合点。`publish_robot_messages()` 在 Outbound Pipeline 之后判定，`publish_robot_messages_nowait()` 在入口判定。
- 被拒时函数直接返回，**不** 入队、不附加 derived owner、不登记 trace。返回值保持 `None`，调用方无法区分「已入队」与「被去重」。
- 判定不产生可见副作用；被拒只留 `debug` 日志。

### 4.2 状态帧准入

- **入口与形态：** `MessageHandler._admit_status_frame(msg) -> bool`，同步，`True` 表示放行。
- **输入：** 出站 `Message`。`payload` 通过 `getattr` 读取，非 dict 或缺 `payload` 属性的帧视为非状态帧放行（出站帧构造方包含 `SimpleNamespace` 等）。
- **读数顺序：** `payload["runtime_state_revision"]` → `payload["revision"]`（裸名别名）→ `metadata["runtime_state_revision"]`（wire 副本）。**不读** `goal_revision`——它是 Goal 的代际令牌，混入会永久误挡同会话其它帧。
- **成功结果：** 有效版本推进水位。终态按下表登记，Web 临时登记不改变版本水位。

| 错误 / 边界条件 | 判定位置与时机 | 对外结果 | 状态与副作用 |
| --- | --- | --- | --- |
| `revision` 为 `True` / `-1` / `1.5` / `"5"` / `None` | 归一化（`normalize_revision`） | 视为缺失，放行 | 不推进水位 |
| `revision` 为 `3.0` | 归一化 | 归一为 `3` | 正常比较 |
| 同主键 `revision` 不高于水位 | 水位比较 | 丢弃 | 水位不变 |
| Web 无版本轮次通知 | 终态表 | 同轮仅无记录时放行 | 临时登记 |
| 临时登记后收到同键权威终态 | 终态表 | 放行一次 | 改为已确认，保留 FIFO 顺序 |
| 同 `(session, request, 作用域)` 的同轮权威终态第二次到达 | 终态表 | 丢弃 | 表不变 |
| 判定体内抛异常 | `try` 包裹整个判定体 | 放行 + `warning` | 可能部分推进 |

同一持久请求可服务多轮。只有同键、带有效版本且通过水位校验的 `chat.processing_status` 真值忙态才撤销旧终态；`live_replay=true` 或 `runtime_event.replayed=true`、缺少显式请求 ID、快照均不撤销。保留版本水位。

### 4.3 流收尾补发判定

有效忙态同时清除匹配流上轮的 Push、流主终态和后台完成记录。被拒绝入队的结束帧不登记完成。`_owner_terminal_streams` 只记录归属本流的结束帧，不能用外部专家的结束状态代替。

`_process_stream_impl` 的 finally 中，`already_terminal = has_processing_status_false or push_terminal_published`，`_will_broadcast` 与最终补发守卫都用它。

- `push_terminal_published` 必须在 `_pop_stream_tracking_and_broadcast([rid])` **之前**快照：`_pop_stream_tracking()` 会 discard 该标记，晚读恒为假。
- `_note_push_processing_terminal(request_id, payload)` 仅在 payload 是 dict、`event_type == "chat.processing_status"`、`is_processing is False`、且 `request_id` 仍在 `_stream_tasks` 中时写入。Supervisor 恢复帧的 `request_id` 实为 `execution_id`，无条件当流 rid 会误挡真正流的补发判定。

### 4.4 飞书终态回落抑制

- **入口与形态：** `FeishuChannel._handle_cardkit_streaming_event()` 的 `chat.processing_status` 分支。
- **主键：** `f"{msg.id}\0{receive_id}\0{id_type}"`，与 CardKit 会话 key 同构。
- **重复终态：** 直接返回 `True`，不回落 `"[状态] 已完成"`、不发送消息。
- **撤销：** 同一 key 再收到 `is_processing is True` 时 `forget()` 该标记——续跑、补问会让同一 request 重新变忙，新的终态必须照常渲染。
- 不建第二套 revision 水位：网关与渠道同进程、同时失效，不构成故障域隔离；真正的第三道防线是上游 `after_revision` 回放游标。

## 5. 状态与生命周期

| 数据 | 创建 | 更新 | 释放 |
| --- | --- | --- | --- |
| revision 水位 | 首个带合法 revision 的状态帧 | 每次放行且 revision 合法 | 容量 LRU 淘汰；`stop_forwarding()` 清空 |
| 终态登记 | 首个放行的完整终态 | 临时记录可确认一次 | 同键有效忙态撤销，容量 FIFO 淘汰，`stop_forwarding()` 清空，保留已结束请求的记录以拦截迟到重复帧 |
| push 终态标记 | server_push 发布流终态 | 同一 rid 重复写入无变化 | `_pop_stream_tracking(rid)`；`stop_forwarding()` |
| 飞书终态标记 | 渲染终态 | 同 key 重新变忙时撤销 | 容量 FIFO 淘汰；`stop()` 清空 |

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
| I-10 Web 两种到达顺序、流式通知与推送 | `tests/unit_tests/gateway/test_message_handler_processing_status.py`、`test_stream_round_terminal.py` |
| I-2、读数顺序、`goal_revision` 排除 | `tests/unit_tests/common/test_revision_watermark.py` |
| §4.3 收尾补发 | `tests/unit_tests/gateway/test_issue_5448_zombie_stream_terminal_frame.py`、`test_message_handler_stream_cancel.py` |
| §4.4 飞书回落抑制 | `tests/unit_tests/channel/test_feishu_duplicate_terminal.py` |
