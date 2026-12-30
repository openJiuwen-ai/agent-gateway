---
id: F_20261230_1101_import-guard-source-encoding
title: 反向依赖守卫按 Python 源码规则识别编码
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [scripts]
files: [scripts/check_no_jiuwenswarm_import.py, tests/unit_tests/test_import_guard.py]
designs: []
design_note: 仅修正既有 AST 守卫的源码输入，不改变依赖规则、命令参数、基线键或报告格式。
---

# 反向依赖守卫的源码读取

Refs #121。`collect` 改为传入源码字节，`scan_source` 继续接受字符串。
由 Python 解析器处理文件头和编码声明，不另写解码规则，也不通过修改被扫描文件消除误报。
扫描范围、静态与常量动态导入匹配和基线对照不变。依据[依赖边界规则](../../rules/dependency-boundaries.md)，
故障见[编码误报](../bugfix/scripts/B_20261230_1101_import-guard-source-encoding.md)。

Windows、Python 3.14.0，`2d97748fe` 加本项差异。`python -m pytest --no-cov -q -o log_cli=false`
运行 `tests/unit_tests/` 下 `test_import_guard.py`、`gateway/test_channel_manager_file_fanout.py`、
`gateway/test_protocol_runtime_business_boundaries.py` 及 `channel/test_transport_stall_guard.py`，
60 项通过。用干净基线 `--include-tests --update-baseline` 生成仓外快照后，在候选执行
`--include-tests --json --baseline`：退出 0，新增 0、修复 1。默认扫描及追加测试的无基线扫描均退出 1，
保留 `workspace.py` 原有五条依赖。未运行全仓或其他 Python 版本；修改解析器输入或基线键时重验。
