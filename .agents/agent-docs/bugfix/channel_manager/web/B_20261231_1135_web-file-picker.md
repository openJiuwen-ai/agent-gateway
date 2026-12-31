---
id: B_20261231_1135_web-file-picker
title: 单文件选择器误开父目录且无法按扩展名筛选
type: B
author: lizhiyuan
author_email: lizhiyuan65@huawei.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - agent_gateway/channel_manager/web/directory_picker.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
  - tests/unit_tests/gateway/test_dialog_capture.py
designs: []
design_note: 修复现有本地单文件选择器，新增可选筛选参数，沿用原有返回格式，无独立设计文档。
---

# 单文件选择器的起始目录与扩展名筛选

## 现象与根因

[jiuwenswarm #8759](https://gitcode.com/openJiuwen/jiuwenswarm/issues/8759)。
调用 `path.select_file` 时，传入已有目录却会打开上一级目录。处理函数对
`initial_path` 一律取父目录，且没有将调用方指定的文件类型传给本机选择器。
因此在 Windows 上选择表格文件时，默认仍只显示可执行文件。

## 修复决策

- 已有目录直接作为起点。文件路径仍使用父目录，找不到可用目录时依次尝试 `initial_dir` 和用户主目录。
- 仅对传入非空 `extensions` 的请求设置筛选条件。用户选定文件后再核对扩展名，避免手动输入文件名时绕过筛选。
- macOS 的 [choose file](https://developer.apple.com/library/archive/documentation/LanguagesUtilities/Conceptual/MacAutomationScriptingGuide/PromptforaFileorFolder.html) 支持不带点的扩展名，重试时保留自定义后缀。Linux 的 zenity 和 yad 使用带名称的筛选器，kdialog 和 tkinter 直接使用文件名模式。
- 第三方 Agent 选择可执行文件时不传筛选条件，继续使用原有标题和平台默认选项。多文件接口 `path.select_files` 保持不变。参数和错误码见 [Gateway Web API](../../../../../docs/zh/reference/gateway-web-api.md)。

## 验证

在 Windows 上使用 jiuwenswarm 已有的虚拟环境执行以下命令，339 项测试全部通过。
测试模拟本机对话框，覆盖起始目录、扩展名筛选、取消操作和错误返回。
先选择表格，再选择第三方 Agent 的可执行文件，第二次请求恢复了默认筛选选项。
未操作真实系统对话框。

```powershell
python -B -m pytest -o addopts= -o log_cli=false --asyncio-mode=auto -p no:cacheprovider --tb=short -q tests/unit_tests/gateway/test_app_web_handlers.py tests/unit_tests/gateway/test_dialog_capture.py
```
