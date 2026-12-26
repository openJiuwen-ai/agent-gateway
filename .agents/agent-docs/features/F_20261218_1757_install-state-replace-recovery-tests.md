---
id: F_20261218_1757_install-state-replace-recovery-tests
title: 补充扩展安装状态写入失败恢复测试
type: F
author: haidiniao
author_email: haidiniao@126.com
modules:
  - agent_gateway/extensions_v2/management
files:
  - tests/unit_tests/gateway/extensions_v2/test_install_state_replace_failure.py
designs: []
design_note: 仅补充测试，沿用现有 ExtensionInstallState 接口与 openjiuwen 安装状态实现，无实现改动。
---

# 补充扩展安装状态写入失败恢复测试

2026-12-18，Refs #386。扩展安装状态写入失败时，旧状态文件需要保持可读，并且后续操作
可以继续写入。底层 `replace_install_file` 对 Windows 占用类错误有限次重试，现有测试未覆盖
重试与失败后的恢复。

## 决策

在真实临时目录通过 `ExtensionInstallState.for_install_dir` 打开状态存储，替换
`openjiuwen.core.extension.install_state.os` 注入目标文件替换失败，错误使用带
`winerror=32` 的 `PermissionError` 子类以在非 Windows 平台命中重试分支。

覆盖暂时失败两次后自动重试保存成功、持续失败抛出异常且原文件字节不变并回收 `.tmp`、
释放失败后删除记录成功，并在每种场景重新打开状态存储核对可见数据。不验证多进程并发写入。

## 验证

- Windows / Python 3.13.14，项目 `.venv`（pytest 9.2.0），在分支
  `chore/386-install-state-recovery` 执行
  `python -m pytest tests/unit_tests/gateway/extensions_v2/test_install_state_replace_failure.py tests/unit_tests/gateway/extensions_v2/test_install_state_update_time.py --no-cov -q`，
  7 项通过（新增 3 项与既有 4 项）。
- 覆盖暂时占用后的自动重试、持续占用后的异常传播、原文件保持和释放事务后的再次删除。
  未在真实 Windows 文件占用场景下验证。
