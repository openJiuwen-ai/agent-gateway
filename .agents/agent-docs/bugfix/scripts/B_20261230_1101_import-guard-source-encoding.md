---
id: B_20261230_1101_import-guard-source-encoding
title: UTF-8 BOM 误报让反向依赖守卫看不到文件内的导入
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [scripts]
files: [scripts/check_no_jiuwenswarm_import.py, tests/unit_tests/test_import_guard.py]
designs: []
design_note: 修正单个工具对合法 Python 源文件的解析，不扩展允许的依赖或基线。
---

# 带 BOM 的文件被整份标记为语法错误

`2d97748fe` 上 `python scripts/check_no_jiuwenswarm_import.py --include-tests` 将
`tests/unit_tests/gateway/test_channel_manager_file_fanout.py` 报为第 1 行语法错误，
但其 20 项测试通过。文件以 `EF BB BF` 开头；手工按 UTF-8 解码后，字符串中的 BOM 被当作源码字符。
`ast.parse` 直接解析原字节可读到 7 个导入节点，均非禁止依赖。

工具按文件与模块名比较基线。同一文件只要始终被标成 `<syntax-error>`，快照中已有该项时，
新增的禁止导入也不会被报告。`tests/unit_tests/test_import_guard.py` 用临时文件和临时快照
从 `main()` 验证：仅扫描生产目录时忽略测试，追加测试时应报告新增动态导入，旧解析错误列为已修复。
另覆盖合法 BOM、静态导入、声明非 UTF-8 编码及真正语法错误的行号。Windows / Python 3.14.0，
原实现 5 败，修正后 5 过。未更改既有基线文件。见[实施记录](../../features/F_20261230_1101_import-guard-source-encoding.md)。
