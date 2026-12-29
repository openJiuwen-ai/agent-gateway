---
id: F_20261222_2249_file-picker-dialog-tail-share
title: 文件选择器对话框后端共用输出收尾与 Linux 参数拼装
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/file_picker.py
  - tests/unit_tests/gateway/test_file_picker_dialogs.py
designs: []
design_note: 单模块内对话框输出收尾与 zenity / yad 参数拼装去重，函数名与入参不变，按 jw-coding-flow 评估无需独立设计。
---

# 文件选择器对话框后端共用输出收尾与 Linux 参数拼装

2026-12-22，Refs #121。`channel_manager/web/file_picker.py` 里 4 个后端各自内联同一段收尾：把对话框 stdout
按行切开、丢掉空行、交给 `_normalize_selected_paths`、再 `return paths or None`；zenity 与 yad 还各自拼一份
形态相同的 argv（程序名、选择开关、`--title=`、`--filename=`、`--file-filter=`，多选时追加 `--multiple`）。

现在新增 `_nonempty_lines(stdout)` 与 `_selected_paths_from_stdout(stdout)` 承担输出收尾，macOS、zenity、
tkinter 子进程三个后端直接调用；yad 因为要先做 `|` 拆分，只复用 `_nonempty_lines`。新增
`_linux_files_command(program, select_flag, *, initial_dir, multiple_args)` 承担 argv 拼装，zenity / yad
各传自己的多选参数。生产代码 +43/−30，测试 +251（26 个新用例）。

## 保留的差异（显式留在各后端，未统一）

| 差异 | zenity | yad | kdialog | tkinter 子进程 | macOS |
| --- | --- | --- | --- | --- | --- |
| 选择开关 | `--file-selection` | `--file` | `--getopenfilename` + 位置参数 | `sys.executable -c` | osascript |
| 多选参数 | `--multiple`、`--separator=\n` | `--multiple` | `--multiple` | 环境变量 `JIUWEN_FILE_PICKER_MULTIPLE` | AppleScript `with multiple selections allowed` |
| 输出解析 | 非空行 | 非空行 + 单行 `|` 拆分 | `strip()` 后优先按换行 | 非空行 | 非空行 |
| 失败标签 | `zenity failed` | `yad failed` | `kdialog failed` | `tkinter subprocess failed` | `run_osascript_dialog` 内部 |

## 决策

- **kdialog 不并入**：argv 是位置参数形态（`--getopenfilename <dir> --title <title>` 加过滤器串），输出解析也不同
  （先 `strip()`，有换行按行、否则整串当一个路径）。并入需要另一套参数模型，属于另一种实现而非同一段重复。
- **yad 只复用 `_nonempty_lines`**：它的 `|` 拆分发生在"取非空行"之后、归一化之前，强行塞进
  `_selected_paths_from_stdout` 只会把差异藏进回调或开关。
- **多选参数由调用点给出（`multiple_args`）**：zenity 需要额外的 `--separator=\n`，yad 不需要；共享函数不判断
  "是否多选"，只按调用点给的顺序追加。
- **函数名与入参不变**：`_select_files_linux` 的候选链按名引用 4 个后端，`test_dialog_capture.py` 也直接调用
  `_try_tkinter_subprocess_files`。
- **不再包一层 `run_dialog_capture` + `decode_dialog_stdout`**：这两行已经是 `dialog_capture` 的既有抽象，
  tkinter 子进程还要额外传 `env`，再包一层收益不足。

## 拒绝的方案

- **把 kdialog 并入 `_linux_files_command`**：需要可选的"位置参数模式"，契约比它消除的重复更复杂。
- **用表驱动把 4 个后端收敛成一处循环**：候选链只有 4 项，且各自 argv、输出解析与失败标签都不同。
- **顺带统一 `_select_files_windows_tk` 的收尾**：它拿到的是 tkinter 返回值（`str` / `tuple`）而不是 stdout，
  不属于同一段。
- **把 `directory_picker.py` 一起改**：那是 #1221 已交付的另一个问题（单选路径、没有行拆分）。

## 验证

- **差分对照**：基线 `bf6309cd7` 的 `file_picker` 从 git blob 载入，与候选同进程跑同一矩阵
  （4 个 `_try_*_files` × 8 种 initial_dir × 2 种多选 × 15 种 returncode / stdout / stderr × 3 种捕获异常；
  `_select_files_macos` × 8 种 initial_dir × 2 种多选 × 8 种 osascript 输出；
  `_select_files_linux` 全链 × 8 种 initial_dir × 2 种多选 × 15 种 completed × 6 种 `which` 可用组合，
  再加 2 种捕获异常 × 6 种 `which` = 4640 组），比较返回值、抛出异常、实际执行的 argv / kwargs / env、
  osascript 脚本与日志记录，0 处不一致。
- **相关单测**：新增 `test_file_picker_dialogs.py` 26 项，与 `test_file_picker.py`、`test_dialog_capture.py`
  同跑 43 项通过。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9926 通过 / 47 失败 / 7 错误（10018 项）；
  基线与第 5–7 轮同为 `bf6309cd7`，复用该基线运行：9901 通过 / 46 失败 / 7 错误（9992 项）。
  候选独有 1 项（`extensions_v2/test_gateway_file_transfer` 的
  `test_import_preparation_refuses_a_target_changed_while_waiting[disconnect]`），基线独有 0 项；
  该用例族在两棵树上各隔离复跑 5 次，候选 3 次失败、基线 2 次失败（失败参数化项不固定），属于既有抖动。
  26 个新增用例全部通过。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未运行 integration 与 `st_test`；真实 Linux / macOS 桌面下的 zenity / yad / kdialog / osascript 未实机验证，
  本轮证据基于对 `run_dialog_capture` / `run_osascript_dialog` 的假实现与 argv 比对。

## 遗留

- kdialog 的 argv 与输出解析仍是独立形态。
- 4 个后端各自的失败标签仍写在调用点。
- 写这类测试时要先替换 `run_dialog_capture`：tkinter 子进程兜底总会参与候选链，不替换会拉起真实 Tk 对话框并阻塞。
- `channel_manager/web` 无模块级 AGENTS.md 与集中 spec，本轮以真实代码与行为测试为依据。
