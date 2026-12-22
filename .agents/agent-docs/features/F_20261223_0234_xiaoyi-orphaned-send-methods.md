---
id: F_20261223_0234_xiaoyi-orphaned-send-methods
title: 删除 XiaoyiChannel 中零调用方的两个发送方法
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/xiaoyi]
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
designs: []
design_note: 纯删除零调用方的通道发送方法与随之失效的导入，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。
---

# 删除 XiaoyiChannel 中零调用方的两个发送方法

2026-12-23，Refs #121。`agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py` 里
`XiaoyiChannel` 带有两个从未被调用的发送方法：`send_agent_response_to_all`（基线 2090–2112 行，向所有活跃 WebSocket
连接广播预构建的 `agent_response`）与 `send_xiaoyi_phone_tools_command`（基线 2155–2212 行，按 A2A `artifact-update`
格式向手机端下发 Command 指令）。两者都随 `97be4c72a`（2026-10-29，"包名对齐 agent-gateway"）进入本仓，
此后没有任何调用方；`scan_dead3.py`（≥20 行、零代码引用）对两者的引用统计为 `refs=none`，`rg` 全仓也只命中定义本身。
留着它们会让人以为小艺通道仍具备"广播 agent_response"与"手机端 Command 下发"两条链路。

本轮删除这两个方法与随之失去用途的 `uuid` 导入：生产代码 −84、插入 0（`git diff --numstat` 口径，1 个文件）。

## 删除内容

| 范围 | 删除 | 说明 |
| --- | --- | --- |
| `XiaoyiChannel.send_agent_response_to_all` | 23 行 | 遍历 `self._ws_connections` 调 `_safe_ws_send`，全部失败时抛 `RuntimeError` |
| `XiaoyiChannel.send_xiaoyi_phone_tools_command` | 58 行 | 构造 JSON-RPC `artifact-update` 包装 `agent_response` 下发 Command，返回是否发送成功 |
| 导入 | 1 项 | `import uuid`（唯一使用点是 `send_xiaoyi_phone_tools_command` 内的 `uuid.uuid4()`） |

## 保留的路径（逐个核实仍在用）

- `_safe_ws_send`（候选第 2077 行定义）仍被 4 处在用实现调用（候选第 1389、1400、1973、2062 行），未改动。
- `artifact-update` 仍有在用实现（候选第 1951、2033 行），与被删方法的 JSON-RPC 包装无关。
- `self._ws_connections`、`self.config.agent_id`、`json`、`Any`、`logger` 等被删方法用到的符号在文件内仍有其他使用点，
  无级联孤儿（唯一级联项是 `uuid` 导入）。
- 与已开草稿 PR #1228（`codex/xiaoyi-orphaned-helpers`，删除 `xiaoyi_utils/formatter.py` 与 `media.py` 的孤儿助手）
  文件不重叠：本轮只改 `xiaoyi_connect.py`。

## 核实方式（删除无效路径前）

- **gateway 全仓**：`rg -w` 复核 `send_agent_response_to_all`、`send_xiaoyi_phone_tools_command`、`phone_tools`，
  覆盖 `agent_gateway/`、`tests/`、`docs/`、`.agents/`、`scripts/`、`st_test/`、`examples/`——除方法定义与其内部日志文本外零命中。
- **母仓**：两个 jiuwenswarm 检出（`a693d6a0c8d7e3f76b7886677ffdb18b7763334f`、
  `4771ebb77e88c2a8082595d6bd061eb56e24938a`）零命中；钉住的 agent-core 源码树与 `.venv/Lib/site-packages` 零命中。
- **动态注册**：`scan_dead3.py` 统计 `refs=none`（无字符串常量引用）；通道由
  `application/optional_channels.py` 的 `importlib.import_module` 加载模块，但方法名从未以字符串或 `getattr` 形式出现。
- **历史**：`git log -S` 显示两个方法只在 `97be4c72a` 引入时出现过，此后没有新增调用或改动。

## 决策

- **两个方法一起删除**：同属"零调用方的小艺出站发送能力"，同文件、同一问题，拆开只会制造两个半截孤儿。
- **连同 `import uuid` 删除**：唯一使用点在被删方法内，保留即孤儿。
- **不新增测试**：删除零调用方代码没有可观察行为可测；正确性由零引用核实 + 导入冒烟 + 现有用例与全量回归证明。
- **不恢复、不改变任何在用行为**：本轮只清理遗留实现；小艺通道的其余出站路径（`_safe_ws_send` 的 4 个在用调用点）未改动。

## 验证

- **导入冒烟**：`import agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_connect` 成功；
  `send_agent_response_to_all` / `send_xiaoyi_phone_tools_command` 不再是 `XiaoyiChannel` 属性，`_safe_ws_send` 仍在，
  模块不再导入 `uuid`。
- **定向运行** `pytest tests/unit_tests/channel` 加 6 个 xiaoyi 测试文件（`test_xiaoyi_tls_context.py`、
  `test_xiaoyi_session_task_map.py`、`gateway/test_xiaoyi_team_delivery.py`、`test_xiaoyi_stream_accumulation.py`、
  `test_xiaoyi_session_reuse.py`、`test_xiaoyi_push_clip.py`）：1280 passed / 2 failed / 4 skipped；两项失败
  （`test_base_ws_channel_outbound_queue::test_slow_connection_overloads_alone_and_is_closed_with_1013`、
  `test_web_revocation_gate::test_the_dispatch_recheck_works_with_a_real_connection_index`）在基线 junit 中已存在。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4` 跑两次：
  - 第一次 9899 通过 / 48 失败 / 38 跳过 / 7 错误（9992 项），junit 比对 baseline-only 0、candidate-only 2：
    `extensions_v2/test_gateway_file_transfer::test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`
    （已知抖动家族）与 `extensions_v2/test_gateway_package_management::test_disabling_staged_upgrade_keeps_the_running_version_and_claim`。
  - 第二次 9900 通过 / 47 失败 / 38 跳过 / 7 错误（9992 项），baseline-only 0、candidate-only 1，仅剩
    `file_transfer[reload]`（同一抖动家族，参数在 `[reload]` / `[disconnect]` 之间漂移）。
- **未复现项的补充取证**（针对第一次出现的 `test_disabling_staged_upgrade_keeps_the_running_version_and_claim`）：
  失败信息是 pytest 临时目录里的 `FileNotFoundError`
  （`...pytest-2444\popen-gw2\test_disabling_staged_upgrade_0\extension_pkgs\demo.gateway\0.2.0\manifest.json`），
  属 extensions_v2 冲突解决阶段的暂存包文件缺失；该测试文件对 xiaoyi 零引用，被删方法也无任何调用方。
  同一候选树隔离复跑 11 次（1 次失败、10 次通过）、按文件并行（`-n 4`，90 项）复跑 3 次全部通过、
  第二次全量通过；基线树隔离 11 次与文件级并行 3 次全部通过。未能在任一棵树稳定复现，按环境抖动记录。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。未运行 integration 与 `st_test`。

## 遗留

- `send_xiaoyi_phone_tools_command` 属"手机端 Command 指令下发"能力，当前没有任何调用方；若产品要恢复，需要重新接线
  （本轮不恢复、不改变任何在用行为）。
- 小艺通道其余代码未做死代码审查；`xiaoyi_utils` 的孤儿助手由草稿 PR #1228 单独处理。
