---
id: F_20261222_2225_linux-dialog-args-share
title: 目录选择器 zenity / yad 对话框参数拼装去重
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/directory_picker.py
  - tests/unit_tests/gateway/test_directory_picker.py
designs: []
design_note: 单文件内 zenity / yad 的目录与文件对话框参数拼装去重，函数名与入参不变，按 jw-coding-flow 评估无需独立设计。
---

# 目录选择器 zenity / yad 对话框参数拼装去重

2026-12-22，Refs #121。`channel_manager/web/directory_picker.py` 里 Linux 后端有 4 个函数各自内联同一段调用：
拼 `[program, select_flag, ("--directory",), f"--title={title}", f"--filename={initial_dir.rstrip(os.sep) + os.sep}"]`，
再 `run_dialog_capture(command)`，最后 `_normalize_selected(decode_dialog_stdout(completed, failure_label=f"{program} failed"))`。
`_try_zenity` / `_try_yad`（目录）与 `_try_zenity_file` / `_try_yad_file`（文件）四份逐行同构，差别只有
程序名、选择开关、是否带 `--directory`、标题常量与失败标签。

现在拼装与收尾只保留一份：新增私有 `_run_linux_file_dialog(program, select_flag, *, directory, initial_dir, title)`，
4 个调用点各变成一次调用。生产代码 +32/−34，测试 +133（12 个新用例）。

## 保留的差异（显式留在调用点，未统一）

| 差异 | zenity | yad |
| --- | --- | --- |
| 选择开关 | `--file-selection` | `--file` |
| 目录模式 | 额外 `--directory` | 额外 `--directory` |
| 标题 | 目录用 `_DIALOG_TITLE`，文件用入参 `title` | 同左 |
| 失败标签 | `zenity failed` | `yad failed` |

`failure_label` 不再由调用点手写，而是由 `f"{program} failed"` 生成，四个标签与基线逐字一致。

## 决策

- **保留 4 个同名薄封装**：`select_directory_native` / `select_file_native` 的后端候选链按函数名引用
  （`_try_zenity` → `_try_kdialog` → `_try_yad` → `_try_tkinter_subprocess`），改名或改成表驱动会牵动
  候选链、顺序语义与既有 monkeypatch 点。薄封装各 4–6 行，收益已体现在拼装与收尾只写一次。
- **目录 / 文件共用一个函数**：两者只在 `--directory` 一个开关上不同，用关键字参数 `directory` 表达，
  不为目录模式单独再抽一层。
- **kdialog 不并入**：`_try_kdialog` / `_try_kdialog_file` 的 argv 形态不同（`--getexistingdirectory` /
  `--getopenfilename` 后接位置参数，而不是 `--title=` / `--filename=` 开关），并入需要另一套参数模型，
  属于另一种实现而非同一段重复。

## 拒绝的方案

- **把 kdialog 并入共享函数**：需要引入可选的"位置参数模式"，会让 `_run_linux_file_dialog` 的调用契约
  比它消除的重复更复杂。
- **一并改 `file_picker.py` 的 `_try_zenity_files` / `_try_kdialog_files` / `_try_yad_files`**：
  三者入参形态不同（多文件选择），且不属于本次目录选择器的调用链，属于另一个独立问题。
- **表驱动后端链**：候选链只有 4 项且各自参数形态不同（zenity/yad 开关、kdialog 位置参数、tkinter 子进程），
  表驱动会把差异藏进数据。

## 验证

- **差分对照**：基线 `bf6309cd7` 的 `directory_picker` 从 git blob 载入，与候选同进程跑同一矩阵
  （6 个 `_try_*` 函数 × initial_dir 形态 × title × returncode × stdout × stderr × 捕获异常，
  加上 `select_directory_native` / `select_file_native` 全链 × 6 种 `which` 可用组合 = 6000 组），
  比较返回值、抛出异常、实际执行的 argv 与失败标签，0 处不一致。
- **相关单测**：新增 `test_directory_picker.py` 12 项（argv 形态、归一化成功路径、空 stdout 返回 `None`、
  各程序失败标签、kdialog 形态未变、捕获异常向上传播），与 `test_file_picker.py`、
  `test_dialog_capture.py` 同跑 29 项通过。
- **全量单测**：`pytest tests/unit_tests --no-cov -n 4`。候选 9912 通过 / 47 失败 / 7 错误（10004 项）；
  基线与第 5、6 轮同为 `bf6309cd7`，复用该基线运行：9901 通过 / 46 失败 / 7 错误（9992 项）。
  候选独有 1 项（`extensions_v2/test_gateway_file_transfer` 的
  `test_import_preparation_refuses_a_target_changed_while_waiting[reload]`），基线独有 0 项；
  该用例族在两棵树上单独复跑同样失败（基线失败于 `[disconnect]`，候选失败于 `[reload]`），属于既有抖动。
  12 个新增用例全部通过。
- **守卫脚本**：`scripts/check_no_jiuwenswarm_import.py` 仍是基线的 6 条既有记录，本轮未新增。
- **环境**：Windows、Python 3.14、仓库 `.venv`；`PYTHONPATH` 指向钉住的 agent-core 源码。
  未运行 integration 与 `st_test`；真实 Linux 桌面环境下的 zenity / yad / kdialog 未实机验证，
  本轮证据基于对 `run_dialog_capture` 的假实现与 argv 比对。

## 遗留

- `file_picker.py` 的三个 `_try_*_files` 仍是三份独立实现。
- kdialog 两条路径与 zenity / yad 未统一 argv 形态。
- `channel_manager/web` 无模块级 AGENTS.md 与集中 spec，本轮以真实代码与行为测试为依据。
