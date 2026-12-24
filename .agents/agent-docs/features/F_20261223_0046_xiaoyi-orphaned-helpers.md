---
id: F_20261223_0046_xiaoyi-orphaned-helpers
title: 删除 XiaoYi 适配器里无调用方的响应构造与图片提取代码
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/im_platforms/xiaoyi]
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_utils/formatter.py
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_utils/media.py
designs: []
design_note: 纯删除无调用方代码，不改任何在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。
---

# 删除 XiaoYi 适配器里无调用方的响应构造与图片提取代码

2026-12-23，Refs #121。`d5a46b346`（已合入 develop）清理过一次 `xiaoyi_utils/formatter.py`，但留下了 8 个仍然没有调用方的
构造器；`xiaoyi_utils/media.py` 的图片提取助手、它的两个数据类以及 `is_pdf_mime_type` 同样没有任何引用。
这些代码与在用的状态映射、媒体下载路径混在同一个模块里，读代码和改代码时都要先分辨哪些还在用。

本轮删除确认零引用的符号：生产代码 +1/−251（`git diff --numstat` 口径，2 个文件）。

## 删除内容

| 文件 | 删除 | 说明 |
| --- | --- | --- |
| `formatter.py` | `_build_agent_response_wrapper`、`_build_json_rpc_response`、`build_status_update_response`、`build_clear_context_response`、`build_tasks_cancel_response`、`build_text_part`、`build_reasoning_text_part`、`build_command_part`（−180） | A2A 响应与消息片段构造器；随之失效的 `json` / `typing.Any` 导入一并删除 |
| `media.py` | `InputImageContent`、`ImageLimits`、`extract_image_from_url`、`is_image_mime_type`、`is_pdf_mime_type`（−71） | 图片提取链路与两个 MIME 判定；随之失效的 `base64` 导入一并删除，小节标题改为 Text Extraction；基线里本就无引用的 `os` 导入一并删除 |

## 保留的路径（逐个核实仍在用）

- `formatter.py` 的 `should_send_as_status_update` / `get_status_state_for_event` / `get_status_text_for_event`：
  `xiaoyi_connect.py:33` 顶层导入。
- `media.py` 的 `is_text_mime_type` / `extract_text_from_url`（`xiaoyi_connect.py:1532` 延迟导入）与
  `MediaDownloadOptions` / `MediaFile` / `build_xiaoyi_media_payload` / `download_and_save_media_list`
  （`xiaoyi_connect.py:1593` 延迟导入）；`_infer_placeholder`、`_fetch_from_url`、`download_and_save_media` 由上述路径调用。

## 核实方式（删除无效路径前）

- **零引用扫描**（`scan_dead.py`，不进仓）：对 4316 个模块级定义统计 `ast.Name`、`ast.Attribute`、字符串常量、
  `import ... as` 别名以及非 Python 文件（pyproject、docs、配置、脚本）里的标识符，定义体自身的引用不计。
  基线里 `xiaoyi_utils` 有 9 个零引用符号；候选里该包已无零引用符号。
- **逐名复核**：`rg -w` 全仓（含 `docs/`、`scripts/`、`tests/`）对每个删除符号确认无命中。
- **导出面**：`xiaoyi_utils/__init__.py` 为空，两个模块都没有 `__all__`；`pyproject.toml` 的
  `[project.scripts]` 只有 `agent-gateway` 与 `agent-gateway-acp`，不涉及本包。
- **级联**：`is_image_mime_type` 在基线里只被本次删除的 `extract_image_from_url` 引用；
  `is_pdf_mime_type` 在基线里本就零引用。两者删除后 `xiaoyi_utils` 没有产生新的孤儿。

## 决策

- **只删零引用符号，不改在用逻辑**：状态映射、下载与文本提取路径一行未动。
- **级联符号一并删除**：`is_image_mime_type` / `is_pdf_mime_type` 属于同一条已失效的图片链路，留着会变成新的死代码。
- **同文件的无引用导入一并删除**：`media.py` 的 `os` 在基线里就没有任何引用（`rg -w os` 只命中导入行），
  与本轮删除的符号同属一类死代码；其余导入（`asyncio`、`logging`、`dataclass`、`Any`、`aiohttp`、`get_xy_tmp_dir`）仍在使用，保留。
- **不新增测试**：删除没有可观察行为可测；正确性由"零引用 + 导入冒烟 + 现有用例与全量回归不变"证明，
  与前几轮删除孤儿模块的做法一致。

## 验证

- **导入冒烟**：`formatter` / `media` / `xiaoyi_connect` 均可导入；逐个导入保留符号并调用
  （`should_send_as_status_update(None) → False`、`get_status_state_for_event(None) → "unknown"`、
  `get_status_text_for_event(None)`、`is_text_mime_type("text/plain") → True`）。
- **定向运行**：xiaoyi 与通道生命周期相关 5 个文件 131 passed / 1 failed；失败项
  `test_optional_channels_lifecycle.py::test_dingtalk_sdk_start_failure_marks_runtime_failed` 在基线树同样失败（既有失败）。
- **全量单测** `pytest tests/unit_tests --no-cov -n 4`：候选 9900 通过 / 47 失败 / 38 跳过 / 7 错误（9992 项）；
  基线 9901 通过 / 46 失败 / 38 跳过 / 7 错误（9992 项）。baseline-only 0；candidate-only 1 项，为
  `extensions_v2/test_gateway_file_transfer::test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`。
  两棵树各隔离复跑该用例 3 次：候选 3 通过 / 1 失败 2 通过 / 2 失败 1 通过；基线 1 失败 2 通过 / 3 通过 /
  1 失败 2 通过，失败参数在 `[disconnect]` / `[reload]` 之间漂移，属既有抖动；本轮只改 `xiaoyi_utils`，与该家族无关。
  删除 `os` 导入之前的第一次候选全量运行为 9899 通过 / 48 失败，candidate-only 2 项同样落在该家族内。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未运行 integration 与 `st_test`。

## 遗留

- `xiaoyi_utils/push.py` 与 `xiaoyi_connect.py` 未做死代码审查，本轮只删确认零引用的符号。
- 仓内仍有其它零引用定义（`scan_dead.py` 在基线报出 81 个 ≥6 行的候选），多数是 FastAPI 路由装饰器注册的
  处理函数或对外契约，未逐个核实，本轮不动。
