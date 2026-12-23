---
id: F_20261222_2034_im-group-progress-share
title: 飞书与企微共用群内进度提示状态机
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager]
files:
  - agent_gateway/channel_manager/im_platforms/group_progress.py
  - agent_gateway/channel_manager/im_platforms/feishu/feishu_connect.py
  - agent_gateway/channel_manager/im_platforms/wecom/wecom_connect.py
  - tests/unit_tests/channel/test_im_group_progress.py
designs: []
design_note: 两侧同构状态机去重，不改提示文案、发送方式、日志与状态语义；渠道差异按参数显式保留。
---

# 飞书与企微共用群内进度提示状态机

2026-12-22，Refs #121。群内进度提示（慢请求延迟补一条极短提示）在 `feishu_connect.py` 与
`wecom_connect.py` 各有一份实现：pending 任务表、已发送集合、调度闸门、延迟发送与
`processing_status` 分支共 7 个方法，两侧各约 80 行，逻辑一致，仅渠道键、提示文案选择与发送方式
不同。两份实现已经出现极性相反的同义方法（飞书 `_should_skip_group_progress_scheduling` 与企微
`_should_schedule_group_progress_hint`），后续修改容易各改一侧。

现在 `agent_gateway/channel_manager/im_platforms/group_progress.py` 的 `GroupProgressTracker` 持有
唯一状态机；两个渠道各保留平台相关的三个钩子（是否适用、选哪条文案、怎么发）。两个渠道文件共
-167/+53 行，新增共享模块 125 行。

## 渠道差异（显式参数化，未统一）

| 差异 | 飞书 | 企微 |
| --- | --- | --- |
| 群 ID 键 | `feishu_chat_id` | `wecom_chat_id` |
| 是否适用 | 群聊且有群 ID | 还要求 `config.group_digital_avatar` |
| 文案选择 | dm→[1]、merged>1→[2]、其余 [0]（3 条文案） | dm 或 `reply_candidate_wecom_user_id`→[0]、merged>1→[1]、其余 [0]（2 条文案） |
| 发送方式 | `_build_card_content` + `_send_feishu_message(chat_id, "chat_id", card, "group_progress:{rid}")` | 仅连接时 `_ws_client.send_message(chat_id, markdown body)`，未连接返回 False |
| 任务名 / 日志前缀 | `feishu-progress-{rid}` / `[FeishuChannel]` | `wecom-progress-{rid}` / `[WecomChannel]` |
| 停止时清理 | 无（基线即不清理） | `stop()` 取消全部 pending 并清空状态 |

日志仍由各自渠道模块的 logger 输出（tracker 接收 logger 实例），logger 名与文案不变。

## 决策

- **为什么保留两侧钩子而不统一**：提示文案、发送通道与 `group_digital_avatar` 闸门都是渠道可观察
  行为；统一会改变某一侧的提示内容或发送时机，属于行为变更而不是重构。
- **发送钩子返回 bool**：企微未连接时不算已发送（保持基线语义，后续仍可重排），飞书发送成功即 True；
  异常仍由共享状态机统一记 warning 且不标记已发送。
- **状态归属 tracker**：`_pending_group_progress_tasks` / `_sent_group_progress_requests` 收敛到
  tracker 内部；渠道侧 4 处清理调用点改为 `self._group_progress.clear(request_id)`，
  `_handle_processing_status_event` 保留为薄封装（消息级 request_id 提取仍属渠道）。
- **延迟秒数在构造时读取**：`delay_seconds=self._GROUP_PROGRESS_HINT_DELAY_SECONDS`；基线在每次
  延迟发送时读取类属性，改后需在实例化前覆盖该类属性（现存代码与测试均无此依赖）。

## 验证

- **差分对照**：基线 `e1d18e795` 的两个渠道模块从 git blob 载入，与候选同进程跑同一矩阵
  （11 种 metadata × 7 种 payload × 4 种 request_id × 3 种预置状态 × 6/7 种步骤序列 × 发送/连接
  模式），飞书 5544 组 + 企微 6468 组 = 12012 组，比较发送调用、状态快照、日志记录与抛出异常，
  0 处不一致。
- **新增单测**：`tests/unit_tests/channel/test_im_group_progress.py` 35 项，覆盖 tracker 的调度闸门、
  取消清理、延迟发送、过期任务、发送失败/未发送语义、`processing_status` 分支与 `cancel_all`，以及
  两侧接线（文案选择、发送形态、logger 名与文案、数字分身闸门、企微 `stop()` 清理）。
- **渠道回归**：`tests/unit_tests/channel` 与飞书/企微相关 gateway 用例 1346 通过 / 2 失败，2 项失败
  在基线同样复现（出站队列 1013、撤销闸门连接索引）。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9924 通过 / 49 失败 / 3 错误，基线
  同命令 9889 通过 / 49 失败 / 3 错误；junit 失败与错误集合逐项一致（各 52 项），候选多出的 35 个
  用例即本轮新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core `c08d6f8a5` 源码。
  未验证完整 `uv sync --locked` 环境。

## 遗留

- 飞书基线没有停止时的 pending 清理，本轮未新增（保持行为）；如需清理应作为独立改动评审。
- 企微 `_send_group_progress_hint` 的 `request_id` 参数仅为对齐共享契约，发送本身不使用。
- 未连接真实飞书/企微；integration 与 `st_test` 未运行。
