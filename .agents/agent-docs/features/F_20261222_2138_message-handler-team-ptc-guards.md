---
id: F_20261222_2138_message-handler-team-ptc-guards
title: message_handler 的 team 与 PTC 守卫共用实现
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_ptc_mode_matrix.py
designs: []
design_note: 两族守卫的同构实现去重，保留同名方法与签名，判定、应答、trace 与日志不变。
---

# message_handler 的 team 与 PTC 守卫共用实现

2026-12-22，Refs #121。`message_handler.py` 在 session 绑定之后、GodView 注册之前用四个守卫拒绝
不合法的 `chat.send`：`team.*` / `ptc.*` 未知 mode，以及非流式通道上的 team / PTC 请求。
两族各有一份判定与一份应答实现，四对方法逐行同构（扫描相似度 0.986 / 0.989），差别只有
族前缀、已知模式判定、提示文案、错误码与日志标签。后续调整守卫（例如新增第三族模式或改提示文案）
需要成对修改两处，容易只改一侧。

首版每种行为只保留一份实现：`_is_unknown_mode_send` / `_reject_unknown_mode_send` /
`_is_unsupported_non_stream_send` / `_reject_non_stream_send`；原 8 个方法保留名字与签名，
改为按族传参的薄封装。生产代码 +94/−102，测试 +24。

## 保留的差异（显式参数化，未统一）

| 差异 | team | PTC |
| --- | --- | --- |
| 族前缀 | `team` | `ptc` |
| 已知模式判定 | `ChannelMode.is_team_mode` | `ChannelMode.is_ptc_mode` |
| 非流式判定 | `cls._is_team_chat_send` | `cls._is_ptc_chat_send` |
| 未知 mode 提示 / 错误码 | `_UNKNOWN_TEAM_MODE_NOTICE` / `UNKNOWN_TEAM_MODE` | `_UNKNOWN_PTC_MODE_NOTICE` / `UNKNOWN_PTC_MODE` |
| 非流式提示 / 日志标签 | `_NON_STREAM_TEAM_NOTICE` / `team` | `_NON_STREAM_PTC_NOTICE` / `PTC` |

mode 的两处取法也保持基线语义：判定用 `str(...).strip().lower()`，应答与日志回显用
`str(...).strip()`（保留原始大小写），未统一。

## 决策

- **保留 8 个同名薄封装**：`test_unknown_team_mode_rejection`、`test_non_stream_team_rejection`、
  `test_ptc_mode_matrix`、`test_message_trace_pipeline` 直接以
  `MessageHandler._reject_unknown_team_mode_send(handler, msg)` 这类未绑定形式调用这些私有方法，
  四个调用点也是逐族判断；保留名字与签名后现有测试零改动，守卫段仍然自解释。
- **共享方法收显式参数而不是"模式族注册表"**：族间差异只有上表几项，按参数传入即可；
  引入注册表属于没有真实复用需求的抽象。
- **新增 PTC 非流式应答用例**：`_reject_non_stream_ptc_send` 此前没有直接用例（只有谓词被测），
  共享实现后补一条断言（`CHAT_FINAL`、`ok=True`、`content` 为 PTC 提示、`is_complete`、
  `enable_streaming=False`），与 team 侧既有用例对称。

## 验证

- **差分对照**：基线 `9a16d5f39` 的 `message_handler` 从 git blob 载入，与候选同进程跑同一矩阵
  （4 个谓词 × 155 + 4 个应答方法 × 196 = 1404 组；覆盖 14 种 mode、5 种 `req_method`、
  2 种 `enable_streaming`、非 dict / 缺字段入参、3 种 metadata、4 种 trace 状态），
  比较谓词结果、发布消息的全部字段、trace 挂载与 span 属性、日志记录（logger 名 / 级别 / 消息）
  与抛出异常，0 处不一致。
- **相关单测**：`test_unknown_team_mode_rejection`、`test_non_stream_team_rejection`、
  `test_ptc_mode_matrix`、`test_message_trace_pipeline` 共 110 项通过（含本轮新增 1 项）。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`，两侧顺序执行。基线 9867 通过 / 49 失败 /
  7 错误（junit 56 项问题）；候选 9870 通过 / 47 失败 / 7 错误（54 项）。候选独有 1 项
  （`test_gateway_listener_lifecycle` 监听器停止），基线独有 3 项（a2a 出站临时目录权限、
  僵尸流终态帧 2 个参数化用例），四项在候选单独复跑全部通过；本轮新增用例在候选全量中通过。
- **规约核对**：`specs/message_handler/S_01_processing-status-dedup` 约束 `publish_robot_messages`
  的状态帧准入，本轮未改变传入的消息与调用方式。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未验证完整 `uv sync --locked` 环境，未运行 integration 与 `st_test`。

## 遗留

- 日志记录的 `filename` / `lineno` / `funcName` 从各族的拒绝方法变为共享方法；logger 名、级别、
  消息文本与格式化参数不变。
- 四个调用点仍是逐族 `if` 串行判断，未改成表驱动；本轮只去重实现，不改守卫顺序与结构。

## !1215 同步 develop 后的修订

`develop@0f93ec76f` 已通过 [!1245 的实施记录](F_20261223_1402_message-mode-rejection-events.md)
所述的 `_publish_mode_rejection` 统一四种回包。保留该方法及四个拒绝入口，不再另建
`_reject_unknown_mode_send` 和 `_reject_non_stream_send`。本 PR 只合并两族的未知模式判断和
非流式判断，保留四个判定入口、原检查顺序和 PTC 非流式应答回归用例。

Windows、Python 3.14，加载 core `c08d6f8a` 和 protocol `3d70ab8a`。四个判定入口覆盖已知模式、
别名、未知前缀、缺失字段、非字典参数、不同请求方法与流式开关，合并结果与 `0f93ec76f`、
原分支 `b1edfff1a` 的 2960 组结果一致。复跑上述四个单测文件及 `test_message_handler_mode.py`、
`test_message_handler_processing_status.py`，221 项通过；`tests/integration/gateway/test_gateway_message_trace.py`
另有 66 项通过。本次未重跑全仓测试或外部 AgentServer 联调。

## !1215 检视：未知模式的判定范围

`_is_unknown_mode_send` 先精确匹配首段，再判断完整模式是否已知。仅凭 `not is_known_mode(mode)`
无法区分其他族与本族非法输入：例如 `ptc.foo` 会被先执行的 team 守卫误报为 `UNKNOWN_TEAM_MODE`。
两个条件用 `and` 短路连接，空串首段不可能等于 `team` 或 `ptc`，无需额外判空。

`test_ptc_mode_matrix.py` 新增 6 个用例，同时检查两个守卫对本族和其他族未知模式、相似前缀及空值的判定。
在上述环境中，两个守卫的 1168 组结果与修订前 `a8122efbc`、`develop@ca251ca12` 均一致。
复跑上述 6 个单测文件和消息追踪集成测试，分别通过 227 项和 66 项；未重跑全仓测试。
