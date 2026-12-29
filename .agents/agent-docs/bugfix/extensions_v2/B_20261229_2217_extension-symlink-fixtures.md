---
id: B_20261229_2217_extension-symlink-fixtures
title: Windows 无创建链接权限时扩展测试未到达业务断言
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [tests/unit_tests/gateway/extensions_v2/_symlinks.py, tests/unit_tests/gateway/extensions_v2/test_gateway_file_transfer.py, tests/unit_tests/gateway/extensions_v2/test_gateway_package_data.py, tests/unit_tests/gateway/extensions_v2/test_gateway_review_hardening.py]
designs: []
design_note: 单个测试目录的环境依赖隔离，不修改扩展运行时。
---

# Windows 符号链接权限与测试准备

2026-12-29，Refs #121。在无创建符号链接权限的 Windows 上，`306231b8a` 的七组下载参数和包目录测试
在 `Path.symlink_to` 抛出 `WinError 1314`，素材测试报 `KeyError: 'url'`。

## 定位与修复

七组下载共用建链接步骤，只有一组读取该路径。包目录测试在链接断言后才检查非法包名。
素材用例在事件处理器中创建文件链接，失败使处理器中断，外层再读取未写入的 URL，掩盖了准备失败。
上传用例则将任意 `OSError` 和 `NotImplementedError` 都当成环境不可用。

准备工作放在需要它的用例中，在触发扩展事件之前尝试真实创建。仅 Windows 缺少创建特权时跳过该用例，
其他错误直接暴露。保留链接被拒绝的断言，不用普通文件替代。无权限时普通路径和 HTTP 断言也必须执行。
范围与结果见[实施记录](../../features/F_20261229_2217_extension-symlink-fixtures.md)。
