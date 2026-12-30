---
id: B_20261230_1343_persistent-output-fixtures
title: 会话附件测试因目录符号链接权限而中断
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [tests/unit_tests/gateway/test_persistent_bindings.py]
designs: []
design_note: 只修正本地文件测试的前置条件，不改变附件投递契约。
---

# 会话附件测试因目录符号链接权限而中断

2026-12-30，`77a34a4bd`。在无创建符号链接权限的 Windows 上运行
`pytest --no-cov tests/unit_tests/gateway/test_persistent_bindings.py`，6 通过、1 失败。
`test_only_matching_original_session_file_can_be_delivered` 在构造目录链接时抛出 `WinError 1314`。
该错误先于目录重定向和非法会话段断言，且原来的非法路径没有对应文件，不能区分文件缺失与路径拒绝。

将三组断言独立执行。测试使用真实临时文件，通过 `samefile` 先确认各负例确实能找到内容匹配的文件。
仅在 Windows 创建目录符号链接报 1314 时改用真实目录联接，其他错误继续使测试失败。
没有整例跳过，也没有用普通目录或模拟的文件属性代替重定向。目录联接证明重解析点分支，
不代替有权限环境中的符号链接验证。复测范围见[实施记录](../../features/F_20261230_1343_persistent-output-fixtures.md)。
