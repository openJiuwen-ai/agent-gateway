---
id: F_20261229_2235_extension-conflict-retry-stop
title: 在释放处理器之前回收包管理器的冲突重试
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2/management]
files: [agent_gateway/extensions_v2/management/registry.py, agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md, tests/unit_tests/gateway/extensions_v2/test_gateway_package_management.py]
designs: []
design_note: 单个包管理器落实已有停机职责，不改变冲突处理策略、共享报告格式或对外接口。
---

# 冲突重试归包管理器停机阶段回收

2026-12-29，Refs #121。沿用 [S_01 包契约](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)
的冲突恢复和提交后收尾要求，补充后台任务的释放顺序。见[故障记录](../bugfix/extensions_v2/B_20261229_2235_extension-conflict-retry-stop.md)。

## 实施

`GatewayPackageManager` 在 `begin_shutdown` 和独立 `close` 中共用 `_stop_conflict_retry`。
首次停止先禁止调度再取消冲突重试；并发进入的调用等待同一任务，不重复取消或抢占管理锁。
重试清理时报告和运行时处理器仍可用。正常路径继续由 `begin_shutdown` 标记报告停止，由 `close` 释放报告所有权。
只在最终关闭报告时回收会晚于处理器释放；仅在轮询顶部检查停止状态也无法阻止已经开始的等待。

未修改前台冲突选择、暂存文件、重试间隔、提交后收尾或成员同步。没有增加业务转发步骤。

## 验证

Windows、Python 3.14.0、锁定 agent-core `386ec4188`；基线 `306231b8a` 与其上本次差异。
使用 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no`：

- `test_gateway_package_management.py -k 'stopping_conflict_retry or keeps_handlers_until_conflict_retry'`：
  以基线 `-c pytest.ini --rootdir=. --import-mode=importlib` 收集候选用例并检查 `registry.py` 实际路径，
  三项均失败；候选三项通过。用临时报告、暂存 ZIP、事件和管理锁控制顺序，检查重复停止仅取消一次、清理先于处理器释放。
- 使用真实缺依赖的安装包和临时报告，局部替换管理器模块的退避等待并暂停浏览器清理，10 次均未在停机后扫描，
  暂存候选保留，运行时返回后无剩余任务。
- `tests/unit_tests/gateway/extensions_v2/` 下包事件、包管理、运行时生命周期、管理同步、独立启用、请求、
  应用设置、浏览器桥、包数据，加 `tests/unit_tests/common/test_extension_cli.py` 和
  `tests/integration/gateway/` 下的 `test_listener_tls.py`、`test_extension_cli_lifecycle.py`：
  `-k 'not test_data_root_and_data_assets and not test_symlinked_package_data_directory_is_refused'` 排除两个
  依赖本机符号链接特权的旧用例，325 通过。

未运行全仓或外部双宿主联调。更改冲突恢复、提交后取消收尾、报告关闭或处理器释放顺序时需复验。
