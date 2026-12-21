---
id: D-20261217-0115-processing-status-dedup
title: 版本化下行帧的单调去重
slug: processing-status-dedup
status: draft
stage: proposals
author: liangfuqi
author_email: liangfuqi1@h-partners.com
reviewers: []
created: 2026-12-17
updated: 2026-12-17
domain: messaging
modules: [common, message_handler, channel_manager]
files:
  - agent_gateway/common/revision_watermark.py
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/im_platforms/message_dedup.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - tests/unit_tests/common/test_revision_watermark.py
  - tests/unit_tests/gateway/test_message_handler_processing_status.py
  - tests/unit_tests/channel/test_feishu_duplicate_terminal.py
tags: [dedup, revision, processing-status, feishu]
scope: 抽出与事件类型无关的 revision 单调水印原语，接入网关出站状态帧；顺带修正两处会产生重复可见消息的缺陷。不改协议、不改上游、不改其它 IM 渠道
related: []
type: D
---

# 版本化下行帧的单调去重

## 1. 问题

飞书单轮对话会出现多条「[状态] 处理中」与「[状态] 已完成」。Web 上看不出问题，因为它用 revision 单调门丢弃旧帧，屏幕无变化；飞书把每条状态帧渲染成一条可见消息，重复即多个气泡。

三股输入叠加，需要三种不同处置：

1. **上游重发同一状态。** Front、Worker、Supervisor 都会把同一个会话投影 revision 再发一次。上游各自有幂等门（Worker 用进程内 `_published_state_revisions`，Front 用回放游标），网关侧没有。
2. **网关 finally 误补发。** `_process_stream_impl` 的补发判定以局部变量 `has_processing_status_false` 为准，而它只在流式 chunk 路径置位；server_push 路径下发的终态不被统计，流结束仍会再补一条。
3. **飞书回落。** 重复终态帧找不到已 finalize 的卡片会话，回落到 `"[状态] 已完成"` 文本并实际发送一条；此时文本缓冲已弹空，兜不住。

第 1 类需要版本单调门；第 2、3 类是独立缺陷，与 revision 无关。

## 2. 目标与非目标

目标：同一轮的每个处理状态，对用户最多可见一次；判定不绑定 `chat.processing_status`，任何带版本号的下行帧都能复用。

不可违反：

- 缺 revision 的帧、非版本化帧**一律放行**。team、专家团、auto_harness、heartbeat、mailbox、cron 的帧本来就没有这个字段。
- 判定内部异常按放行处理，绝不静默吞帧。
- 不改 E2A 协议、不改 `southbound/contracts.py`、不改上游 jiuwenswarm、不改其它 IM 渠道。

非目标：不追求「状态只保留一行、反复更新同一张卡」（属产品行为变更）；不做水印的跨进程持久化。

## 3. 通用原语

### 3.1 `agent_gateway/common/revision_watermark.py`

```python
class RevisionWatermark:
    """按 key 单调放行版本化帧；无版本号的帧永远放行。"""

    def __init__(self, capacity: int = 1024) -> None: ...

    def admit(self, key: tuple[str, ...], revision: object) -> bool:
        """True = 放行（首次或更新），False = 重复（不高于该 key 的水位）。

        放行且 revision 合法时同步推进水印。revision 缺失或非法时放行且不推进：
        它无法证明自己比水位新，推进反而会挡住后续真实帧。
        """

    def peek(self, key: tuple[str, ...]) -> int | None: ...
    def clear(self) -> None: ...


def read_revision(payload: dict, metadata: dict | None = None) -> int | None:
    """取出帧的会话投影版本，取不到返回 None。

    顺序：payload["runtime_state_revision"] → payload["revision"]（裸名别名）
    → metadata["runtime_state_revision"]（wire 副本）。
    归一：bool 排除、整值 float 转 int、负数与非数字视为缺失。
    """
```

`read_revision` 写成模块级函数而非 `RevisionWatermark` 的静态方法：它只做字段读取与归一，不触碰水印状态，放在类上会让「原语不理解业务语义」这条约束变形。

实现约束：一个编号表加 `OrderedDict` 容量淘汰；无锁、无 I/O、无 `await`；key 由调用方决定，原语不理解业务语义。

`read()` 的归一规则与 `channel_manager/web/lifecycle_handlers.py::_lifecycle_entry`（`:102-113`）同口径——那里已经把「revision 是去重与投递序依据、非整值无法安全归一」处理过一遍，不另造一套。

### 3.2 为什么值得抽成公共件

仓库里已有三处各自实现同类判定，只是没人把它独立出来：

| 现有实现 | key | 判定方式 |
| --- | --- | --- |
| `web/lifecycle_handlers.py:181-307` | `(event, resource_id)`；收件人维度再加 `(id(ws), …)` | `revision <= previous` 跳过，`delivered` 表记已投递 |
| `web/web_connect.py:1643-1696` | `(session_id, trace_id)` | 保留最高 revision（`incoming >= held`）后合并下发 |
| `message_handler.py:4355-4369` | `trace.updated` | 只做 `revision >= 1` 校验，单调门在 Web 侧 |

三处都在回答同一个问题：同一 key 上，低 revision 的帧是重复。本次只新增第 4 个使用点，**不迁移**上面三处——它们的 key 语义与副作用各不相同（投递记账、合并节流、仅校验），迁移属于独立重构，与本次缺陷无因果关系。原语写得足够薄，将来需要时可直接替换。

### 3.3 revision 不是单一字段

| 字段 | 来源 | 是否进水位 |
| --- | --- | --- |
| `runtime_state_revision` | Front `admission.py:237`、Worker `dispatcher.py:295`、Supervisor `runtime_supervisor.py:2987`；`build_server_push_wire` 在 wire `metadata` 存一份副本 | 是 |
| `revision`（裸名） | 仅 Supervisor `_publish_recovered`，与上一行同值同源 | 是，末选兜底 |
| `goal_revision` | Goal 终态帧（`interface.py:855`） | **否** |

三者不共用递增方案。会话投影版本由 `execution_state.py` 的 `revision = (old_projection.revision if old_projection is not None else 0) + 1` 分配（`:221`、`:429`），同一 `(state, reason)` 重复提交时直接返回旧投影、不递增（`:398-413`），因此会跳号，也可能多条帧同值——水印只能用「不高于即丢弃」比较，不能假设连续。`goal_revision` 走 `openjiuwen/harness/goal/`：字段默认 `0`（`schema.py:172`），唯一 `+= 1` 在 `touch(bump_revision=True)`，调用点只有 `manager.py:196`（pause，显式不 bump）与 `manager.py:221`（resume 且无在飞 attempt）。它是 Goal 的代际令牌，不是会话序号，混入会永久误挡同会话其它帧。

裸名 `revision` 在上游被广泛复用（git diff 是字符串、配置仓库是乐观锁、`group_execution` 是 schema 版本）。因此读它之前要求三件事同时成立：`runtime_state_revision` 缺失、值为 int、帧属于下方 §4.1 的白名单事件。

## 4. 接入

### 4.1 网关出站：唯一裁决点

在 `publish_robot_messages()` / `publish_robot_messages_nowait()` 入队前判定一次。这两处是全部下行路径的汇合点：`_send_processing_status()` 自产帧、`publish_stream_chunk()`、`_handle_agent_server_push_ordered()`、cron 的 nowait 发布都经过这里。放在各调用点会漏，且新增入口必须记得补。

```python
_STATUS_FRAME_EVENTS = frozenset({"chat.processing_status", "runtime.snapshot"})

def _admit_status_frame(self, msg: Message) -> bool:
    payload = msg.payload if isinstance(msg.payload, dict) else {}
    event_type = payload.get("event_type")
    if event_type not in self._STATUS_FRAME_EVENTS:
        return True                                   # 非白名单事件直通，零开销
    sid = str(msg.session_id or payload.get("session_id") or "")
    scope = msg.app_id or msg.channel_id or ""        # 同一 session 多 app fan-out 时不互相遮挡
    delivery_scope = (msg.metadata or {}).get("delivery_scope") if isinstance(msg.metadata, dict) else ""
    if delivery_scope:
        scope = f"{scope}\0{delivery_scope}"          # 会话主链路与 session_live 旁路各自独立
    if not self._status_frame_watermark.admit(
        ("status", event_type, sid, scope), read_revision(payload, msg.metadata),
    ):
        return False
    if payload.get("is_processing") is False and payload.get("is_complete") is True:
        request_id = str(payload.get("request_id") or "")
        if request_id and sid:
            return not self._status_terminal_requests.is_duplicate(
                f"{sid}\0{request_id}\0{scope}"
            )
    return True
```

要点：

- **白名单含 `runtime.snapshot`。** Supervisor 忙碌时把 `event_type` 发成 `runtime.snapshot`（`runtime_supervisor.py:2983`），但它与终止帧共用同一个投影 revision，因此纳入水位是安全的：忙碌帧 revision 更小，先推进也挡不住后面的终态。反过来排除它会漏挡。
- **key 含 `event_type`。** 其它 revision 空间（`trace.updated`、git diff 水印、配置乐观锁）由事件类型自然隔离，不会被误伤。
- **权威终态必须 `is_processing is False` 且 `is_complete is True`。** 上游目前忙碌帧也置 `is_complete: true`（已知语义毛刺），只看 `is_complete` 会把忙碌帧当终态。
- **裸 false 不进终态去重。** 它表示「单个执行结束」，team 并行成员各自结束都会发一条；去重会提前改变 Web 的 busy 映射与 `_maybe_release_team_busy_affinity()` 的既定口径。
- **终态主键含投递作用域，且只认 payload 里的 `request_id`。** 前者与 revision 水印同理（同一 session 会 fan-out 到多个渠道 / 多个飞书 app，先到的不能挡后到的）；后者是因为 cron 收尾补帧（`scheduler.py:3989-4005`）只有 `id=f"cron-status-<run_id>"` 而没有 `request_id`，拿 `msg.id` 兜底会把这类帧纳入去重、改变既有语义。
- **水印只由「已实际发布」推进**，不按 `session.get_metadata` 的快照 revision 推进。快照是独立 unary 请求，与在飞终态交叉时会把同一 revision 的真实终态永久吞掉，用户将永远看不到「已完成」。快照 revision 的正确用途是上游的回放游标，这一点服务端已在 `releases/0.2.11` 实施。
- **判定失败按放行处理。** `try` 覆盖整个判定体，任何异常都退回纯透传并留告警——宁可多一条可见消息，也不能静默吞帧。
- 终态登记复用既有的 `channel_manager/im_platforms/message_dedup.py::MessageDeduplicator`——有界 FIFO，已被飞书、企微的入站去重使用。终态不需要 TTL：request 结束后迟到的重复终态仍应被挡。

### 4.2 修正 finally 的统计口径

`_stream_processing_finished` 已存在（`message_handler.py:455`），但只在 `publish_stream_chunk()` 写入，server_push 路径的权威终态不写。补一条独立记录而不是复用那张集合：`_stream_processing_finished` 对任何 `is_processing=False` 都会写入，包括挂在本次请求上的外部专家终态，它证明不了「本流自己的完成」；直接复用会吞掉本该补发的收尾 false（`test_expert_terminal_cannot_swallow_owner_cleanup_or_block_it` 与 `test_expert_stream_lifecycle_preserves_request_and_team_route[other_team]` 都会失败）。

1. 新增 `_push_terminal_streams: set[str]`，`_handle_agent_server_push_ordered()` 发布后经 `_note_push_processing_terminal()` 写入。只有 payload 为 `chat.processing_status` 且 `is_processing is False`、且 `rid` 仍在 `_stream_tasks` 里时才写——Supervisor 恢复帧的 `request_id` 实为 `execution_id`，无条件当流 `rid` 会误挡真正流的补发判定。
2. `_process_stream_impl` 的 finally 必须在 `_pop_stream_tracking_and_broadcast([rid])` **之前**快照 `rid in self._push_terminal_streams`。`_pop_stream_tracking()` 会 discard 该标记，晚读恒为假。快照值与既有的 `has_processing_status_false` 合成 `already_terminal`，`_will_broadcast` 与最终补发守卫都用它。

### 4.3 飞书：只修回落，不建第二张水印

重复终态到达时 `_finalize_cardkit_session()` 返回 `False`——`session` 已在上一次 finalize 的 `finally` 里被 `pop`（`:2736-2738`）。`send()` 于是回落到 `_extract_message_content()` 的 `"[状态] 已完成"`（`:2950`）并实际发送；此时 `_stream_text_buffers` 也已 `pop`，缓冲兜不住。

修法：在 `send()` 的 `is_processing is False` 分支登记「该 `(msg.id, 投递目标)` 的终态已渲染」（复用 `MessageDeduplicator`），第二次起直接返回，不回落、不发送。同一 key 再收到 `is_processing is True` 时撤销登记的终态标记（`forget()`）：续跑、补问会让同一 request 重新变忙，那时新的终态必须照常渲染。

不给飞书再加一套 revision 水印。网关与渠道这两层活在同一个进程里，重启时同时失效，不构成故障域隔离；真正的第三道防线是上游已实施的 `after_revision` 回放游标（`state_replay.py:94-100`，只回放严格大于游标的帧）。渠道侧水印还需按投递目标分区、设容量与 TTL，成本高于收益。

## 5. 取舍

| 选择 | 替代方案 | 为什么不选替代 |
| --- | --- | --- |
| 判定收敛在 `publish_robot_messages*` | 每个调用点前置判定 | 4 类入口分散在流、push、cron、审批分支，新增入口必然漏 |
| 白名单事件共用一张水位，key 含 `event_type` | 只让 `chat.processing_status` 进水位 | 忙碌快照与终止帧共用同一 revision 空间，排除只会漏挡；key 含事件类型已隔离其它版本空间 |
| 终态去重按 `(session, request)`，仅权威终态 | 任何 `is_processing=False` 都去重 | 会吞掉 team 并行成员的裸 false，提前改变 Web busy 映射 |
| 水印只由已发布推进 | 按快照 revision 推进 | 与在飞终态竞态，会永久吞掉终态 |
| 飞书只修回落 | 飞书自建 revision 水印 + TTL 清理 | 同进程两道防线同时失效，不构成冗余；成本高、收益低 |
| 把原语放在 `common/` 而不迁移既有三处 | 顺手统一 `lifecycle_handlers` / `web_connect` 的同类逻辑 | 那两处分别带投递记账与合并节流副作用，迁移属独立重构，与本次缺陷无关 |

## 6. 状态与生命周期

| 数据 | 语义 | 归属 | 创建、更新与释放 |
| --- | --- | --- | --- |
| 状态帧 revision 水印 | 该 `(事件, session, app 作用域)` 已发布过的最大 revision | `MessageHandler` 进程内存 | 放行带 revision 的帧后更新；容量淘汰；`stop_forwarding()` 清空 |
| 权威终态登记 | 该 `(session, request, 投递作用域)` 的终态已进入出站队列 | 同上（`MessageDeduplicator`） | 放行权威终态后写入；容量淘汰；不按 request 结束清理 |
| push 终态标记 | 该 `rid` 的终态已由 server_push 路径发布 | 同上（`set[str]`） | 发布后写入；`_pop_stream_tracking()` 与 `stop_forwarding()` 清除 |
| 飞书终态标记 | 该 `(request, 投递目标)` 的终态已渲染 | 飞书渠道实例内存 | 渲染后写入；同一 key 重新变忙时撤销；容量淘汰；`stop()` 清空 |

网关与飞书的水印都是本地投影，不作为上游 `projection.revision` 的权威来源。

## 7. 验证

| ID | 场景 | 预期 |
| --- | --- | --- |
| V-1 | 非白名单帧（`chat.delta` / `chat.final` / `tool_result` / cron 帧）经发布入口 | 全部入队，水印表无变化 |
| V-2 | 同 session 连发两条同 revision 的权威 false | 第二条丢弃，出站一条 |
| V-3 | 同 session 先 rev=5、再 rev=4、再 rev=6 | 5 放行、4 丢弃、6 放行 |
| V-4 | 无 revision 的 team / 专家团帧连发 | 不被水位丢弃；权威终态仅首条放行，裸 false 全放行 |
| V-5 | 同一 request 先裸 false 再权威 false | 两条都放行；此后权威 false 丢弃 |
| V-6 | server_push 已下发权威 false，随后流正常结束 | finally 不补发；`_send_processing_status` 调用次数不增加 |
| V-7 | 飞书同 request 连发两条权威 false | 第二次不回落发「[状态] 已完成」；重新变忙后新终态照常渲染 |
| V-8 | revision 为 `True` / `3.0` / `-1` / `"5"` / 仅 `goal_revision` | 前三种视为缺失放行；`3.0` 归一为 3；`goal_revision` 不读 |
| V-9 | 真机：单轮、重连回放、连续三轮、Web 与飞书双挂 | 每轮 1 条「处理中」+ 1 条「已完成」；快照查询不新增可见消息 |

对应的单测：`tests/unit_tests/common/test_revision_watermark.py`（V-3、V-8 与容量淘汰）、`tests/unit_tests/gateway/test_message_handler_processing_status.py`（V-1、V-2、V-4、V-5、投递作用域隔离、cron 收尾补帧、nowait 入口）、`tests/unit_tests/channel/test_feishu_duplicate_terminal.py`（V-7）。V-6 由既有基线覆盖。

回归基线：`test_message_handler_stream_cancel.py`、`test_issue_5448_zombie_stream_terminal_frame.py`、`test_cron_scheduler.py`（含 `test_background_cron_sends_only_one_processing_terminal` 的计数断言）、`test_web_channel_organization_processing.py`。

## 8. 风险与限制

- 水印为进程内存态，重启后清空。重启后首帧若恰为历史回放帧，会被当作基线接受并渲染一次；上游 `after_revision` 游标已把这类帧大幅削减。
- 上游某 session 的 revision 若回退（会话文件被删或迁移），水位会高于新帧并持续误挡。上线后观察 dropped 日志；必要时再加「水位远高于当前帧则重置」的保守规则，本次不实现。
- 缺 revision 的重复 true 帧不在网关去重。它们不带来可见新信息，飞书侧由卡片 key（`msg.id + 投递目标`）天然幂等。
- 不改变 cron `live_bus` 的 `cron-status-*` 帧行为；该类帧 `payload` 无 `request_id`，不参与终态去重。

## 9. 交接

- 实施项：
  - I-01 `agent_gateway/common/revision_watermark.py`（原语 + 单测）；
  - I-02 `publish_robot_messages` / `publish_robot_messages_nowait` 接线，被拒时仍执行 `_broadcast_task_global_running()`；
  - I-03 新增 `_push_terminal_streams`、server_push 写入点与 finally 快照顺序；
  - I-04 飞书终态回落抑制；
  - I-05 `MessageDeduplicator` 补 `forget()` / `clear()`。
- 顺序：I-01 先落地并单测；I-02 依赖 I-01；I-03、I-04 与 I-02 互不依赖，可并行。
- 未决问题：无。
- 文档同步：新增 `specs/message_handler/S_01_processing-status-dedup.md`，记录去重主键、读数顺序、缺失放行、裸 false 不参与、水印推进时机；`docs/zh|en/reference/gateway-web-api.md` 的「事件全量透传」表述补充状态帧去重。
- 上游契约参考：jiuwenswarm `S_01_session-execution-state-contract.md` §3；服务端回放实现 `server/front/state_replay.py`。
