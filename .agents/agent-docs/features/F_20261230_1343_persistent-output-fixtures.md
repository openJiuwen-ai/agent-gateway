---
id: F_20261230_1343_persistent-output-fixtures
title: 分离会话附件内容校验和目录重定向测试
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [tests/unit_tests/gateway/test_persistent_bindings.py]
designs: []
design_note: 单个测试文件内隔离夹具和平台依赖，无生产改动。
---

# 分离会话附件内容校验和目录重定向测试

2026-12-30，Refs #121。`application/services.py` 将 `resolve_output_file` 注册到
`ChannelManager`，供飞书和钉钉持久投递解析尚未上传的本地附件。此次只更改解析器测试，
不改变文件检查或投递逻辑。根因见[故障记录](../bugfix/channel_manager/B_20261230_1343_persistent-output-fixtures.md)。

共用临时工作区，各用例只准备自己需要的文件，分别核对正常文件、长度及内容不符、非法会话段和目录重定向。
扩展测试的链接辅助函数在无权限时跳过，而这里的解析器明确拒绝 Windows 重解析点，
因此沿用仓内迁移测试的目录联接做法，在权限受限时仍实际调用解析器。

Windows、Python 3.14.0、pytest 9.1.1，执行 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf --durations=3`，
选择 `tests/unit_tests/gateway/` 下五个 `test_persistent_*.py` 及 `test_application_assembly_contract.py`。
基线 `77a34a4bd` 217 通过、1 失败，候选 220 通过、无跳过。单独替换链接创建步骤注入普通权限错误、
文件已存在和未实现异常，三种都原样抛出，未调用目录联接。反向依赖守卫含测试无新增命中。
未跑全仓或外部渠道。修改链接创建、平台或文件系统后需复测，当前环境未运行有权限的目录符号链接分支。
