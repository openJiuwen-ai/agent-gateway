---
id: F_20261222_2138_message-handler-team-ptc-guards
title: message_handler 的 team 与 PTC 守卫共用实现
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [message_handler]
files:
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/gateway/test_message_trace_pipeline.py
  - tests/unit_tests/gateway/test_non_stream_team_rejection.py
  - tests/unit_tests/gateway/test_ptc_mode_matrix.py
  - tests/unit_tests/gateway/test_unknown_team_mode_rejection.py
designs: []
design_note: 合并 team 和 PTC 的私有守卫，保留判定顺序、应答、trace 与日志语义。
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

## 两族的行为差异

| 差异 | team | PTC |
| --- | --- | --- |
| 族前缀 | `team` | `ptc` |
| 已知模式判定 | `ChannelMode.is_team_mode` | `ChannelMode.is_ptc_mode` |
| 非流式判定 | `cls._is_team_chat_send` | `cls._is_ptc_chat_send` |
| 未知 mode 提示 / 错误码 | `_UNKNOWN_TEAM_MODE_NOTICE` / `UNKNOWN_TEAM_MODE` | `_UNKNOWN_PTC_MODE_NOTICE` / `UNKNOWN_PTC_MODE` |
| 非流式提示 / 日志标签 | `_NON_STREAM_TEAM_NOTICE` / `team` | `_NON_STREAM_PTC_NOTICE` / `PTC` |

未知模式判定用 `str(...).strip().lower()`，错误应答与日志回显用 `str(...).strip()`，保留原始大小写。
非流式限制的日志保留原始 mode 值。

## 首版决策

- **保留 8 个同名薄封装**：`test_unknown_team_mode_rejection`、`test_non_stream_team_rejection`、
  `test_ptc_mode_matrix`、`test_message_trace_pipeline` 直接以
  `MessageHandler._reject_unknown_team_mode_send(handler, msg)` 这类未绑定形式调用这些私有方法，
  四个调用点也是逐族判断；保留名字与签名后现有测试零改动，守卫段仍然自解释。
- **共享方法收显式参数而不是"模式族注册表"**：族间差异只有上表几项，按参数传入即可；
  引入注册表属于没有真实复用需求的抽象。
- **新增 PTC 非流式应答用例**：`_reject_non_stream_ptc_send` 此前没有直接用例（只有谓词被测），
  共享实现后补一条断言（`CHAT_FINAL`、`ok=True`、`content` 为 PTC 提示、`is_complete`、
  `enable_streaming=False`），与 team 侧既有用例对称。

## 首版验证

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

## 2026-12-23 检视修订（!1215）

- 移除只转发参数的 8 个私有薄封装，新增 `_unknown_mode_family`、
  `_unsupported_non_stream_family` 和 `_reject_unsupported_chat_mode`。转发循环在 GodView 注册前只调用一次
  共享拒绝入口；未知模式优先于非流式限制，原有判定顺序与终端应答语义保持不变。
- 四个测试文件改为检查模式族判定和共享应答入口，覆盖未知 team / PTC 模式、非流式 team / PTC 模式、
  `code.team` 别名、大小写与首尾空格处理、trace 挂载以及回复字段。三个方法签名均为单行。
- 对照首版 `a9bf866bf` 的 `_forward_loop_impl`，模拟会话绑定注入 mode、GodView 注册和下游分发，
  组合模式、流式开关、发送或取消请求和 metadata。360 组中 60 组只回复一次且未注册 GodView，
  300 组继续处理；两版的分支、应答内容和警告日志一致。
- Windows / Python 3.14、钉住的 agent-core rev `c08d6f8a53d4af7d78d21c5a6de54075be25c8e8`：相关守卫与 trace
  用例 111 项通过；消息处理器相关回归 447 项通过。未重跑全量单测、integration 或 `st_test`。

## 遗留

- 日志记录的 `filename` / `lineno` / `funcName` 从各族的拒绝方法变为共享方法；logger 名、级别、
  消息文本与格式化参数不变。
