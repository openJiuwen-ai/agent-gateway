---
id: F_20261223_1356_web-tk-picker-child
title: Web 目录与单文件选择器共用 Linux Tk 子进程脚本
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/directory_picker.py
  - tests/unit_tests/gateway/test_dialog_capture.py
designs: []
design_note: Web 单模块内合并两个 Tk 兜底脚本，不变更公开接口或平台选择策略，无需独立设计。
---

# Web 目录与单文件选择器共用 Linux Tk 子进程脚本

2026-12-23，Refs #121。`path.select_directory` 本地分支和 `path.select_file` 在线程池中调用原生选择器。
Linux 下 zenity、kdialog、yad 未能提供对话框时，原先两份内联脚本分别维护 Tk 窗口生命周期和退出码。

## 实施决策

- `select_directory_native` 和 `select_file_native` 保留签名。`_run_tkinter_picker` 在子进程主线程创建、隐藏、置顶和销毁 Tk 窗口。
  继续使用 UTF-8 捕获、`decode_dialog_stdout` 和 `_normalize_selected`，不在工作线程直接创建 Tk。
- 子进程只接收固定模式 `DIR` 或 `FILE`，不根据继承环境推测类型。初始路径和标题仍走原有两组环境变量，
  不插入脚本。仅目录使用 `askdirectory(mustexist=True)`，单文件仍用 `askopenfilename`。
- 不与 `file_picker.py` 合并：附件有过滤和多选，见 `F_20261222_2249_file-picker-dialog-tail-share`。
  Windows、macOS、其他 Linux 后端和 AgentOS 目录代理保持原样。

## 验证与限制

- Windows、Python 3.14、仓库 `.venv`，`PYTHONUTF8=1`，使用锁定的 agent-core 和 agent-protocol 源码。
  基线 `25f42ec81` 加新增用例、候选各执行 `python -m pytest --no-cov -q -o log_cli=false`
  后接 `tests/unit_tests/gateway/` 下的 `test_dialog_capture.py`、`test_file_picker.py`、
  `test_file_picker_dialogs.py`、`test_app_web_handlers.py`，各 361 项通过。新增两项经 Linux 后端链启动
  真实解释器，以模拟 Tk 核对两种调用、中文路径、标题及窗口销毁。
- 另用模拟 Tk 对照两版子进程：目录 / 单文件 × 常规 / 空输入 × 选择、取消、缺 Tk、置顶失败、
  lift 失败、聚焦失败、销毁失败，共 28 组。注入另一模式的残留环境值后，退出码、stdout、含调用记录的
  stderr 以及父进程结果或错误消息均一致。未运行真实桌面、全仓测试或端到端集成。

## 2026-12-24 检视修订

Linux 的两个 Tk 候选直接调用 `_run_tkinter_picker`，以 `_TkPickerMode.DIRECTORY` 和 `_TkPickerMode.FILE`
替代布尔开关，删除两个仅转发参数的私有函数。枚举值沿用 `DIR` 和 `FILE`，子进程参数与环境变量名不变。
在 Windows、Python 3.14 上重跑上述四个测试文件，修订前后各 378 项通过。取消用例覆盖两个 Linux 入口，
模拟 Tk 的子进程用例另核对实际模式参数。对比修订前后的目录与单文件选择、取消、缺 Tk 六组场景，
退出码、标准流及父进程结果或错误消息一致。未在真实 Linux 桌面验证。
