---
id: F_20261223_1804_extension-record-updates
title: 扩展安装状态更新只声明变化字段
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2/management]
files:
  - agent_gateway/extensions_v2/management/install_state.py
  - tests/unit_tests/gateway/extensions_v2/test_install_state_update_time.py
designs: []
design_note: 仅在扩展管理内部复用冻结记录，不改变共享文件格式、持锁范围或激活规则。
---

# 扩展安装状态更新只声明变化字段

## 实施与决策

2026-12-23，基于 `ffd2a341f`。`ExtensionInstallState.mark` 标记加载结果、`activate` 激活
目标并停用其他版本时都手工重建整条记录。改用既有的 `dataclasses.replace`，避免状态更新时
遗漏来源、内容更新时间等未改动字段。退役只清除 active 和 enabled，保留旧状态和诊断。
激活继续用 `_with_defaults` 生成标准记录和非空安装时间，沿用旧 domain、digest、update_time
的回填规则。首次写入和覆盖写入对输入的转换留在原处，避免把额外的子类字段带入共享文件。

沿用 `agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md` 中安装记录的
开关和版本选择约定，不改变 `F_20261215_2310_builtin_system_plugins` 的迁移决策。

## 验证与限制

- Windows、Python 3.14.0，core `c08d6f8a`、protocol `3d70ab8a`。`pytest -q --no-cov -o log_cli=false`
  运行 `tests/unit_tests/gateway/extensions_v2/` 下 `test_install_state_update_time.py`、
  `test_active_instance_snapshot.py`、`test_gateway_package_management.py`、`test_management_sync.py`
  和 `test_package_events.py`，基线 180 通过，候选 181 通过。新增双版本用例在原实现也通过。
- 在临时目录固定时间，对照 48 组安装时间、状态、标志和目标版本组合，标记后和激活后读回的
  96 份共享文件快照均与基线一致。未跑全仓或真实双宿主并发联调。
