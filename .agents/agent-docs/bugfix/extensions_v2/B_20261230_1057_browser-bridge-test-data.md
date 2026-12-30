---
id: B_20261230_1057_browser-bridge-test-data
title: 浏览器桥单测向工作目录的宿主外观记录追加测试包
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [tests/unit_tests/gateway/extensions_v2/test_gateway_browser_bridge.py]
designs: []
design_note: 单个测试模块漏传已有数据目录参数，不改变运行时契约。
---

# 浏览器桥测试读写工作目录

`GatewayExtensionConfig(install_dir=tmp_path)` 不会重定向 `data_dir`。两项应用挂载和一项迟到帧测试
启动时从 `extension/gateway/host` 读取外观和开屏记录。挂载用例发布应用级 UI 包时，
`published` 经 `appearance_order.note_installed` 把 `test.browser-controls` 写入默认外观记录。
正常停机不会删除安装历史。改为[统一启动入口](../../features/F_20261230_1057_browser-bridge-test-data.md)，
并在激活时检查临时数据目录下的 `host/appearance.json` 已生成。

Windows、Python 3.14.0、`2d97748fe`。在独立临时工作目录下预置 `appearance.json` 和 `splash.json`，
内容均为 `{"version": 1, "installed": ["existing.theme"]}`。用 `pytest.main` 按仓库 `pytest.ini`
运行 `test_gateway_browser_bridge.py`，在用例期间用 Python 审计钩子观察这两个目标的 `open` 和
`os.rename`，结束后直接比较字节：

- 原始 33 项均通过，但默认文件共打开 6 次、替换 1 次，外观列表追加了测试包。只加新断言后 32 过 1 败。
- 修复后 33 项均通过，默认文件打开和替换均为 0，两份记录不变。其他路径的记录替换从 22 次变为 23 次。
  在仓库工作目录另跑扩大回归也未生成默认外观文件。
