---
id: F_20261229_2217_extension-symlink-fixtures
title: 隔离扩展文件测试的符号链接前置条件
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [tests/unit_tests/gateway/extensions_v2/_symlinks.py, tests/unit_tests/gateway/extensions_v2/test_gateway_file_transfer.py, tests/unit_tests/gateway/extensions_v2/test_gateway_package_data.py, tests/unit_tests/gateway/extensions_v2/test_gateway_review_hardening.py]
designs: []
design_note: 仅调整扩展测试准备，不改变路径检查、生产接口或数据形态。
---

# 扩展文件测试按需创建符号链接

2026-12-29，Refs #121。独立测试准备决策，不替代
[包数据目录](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)、
[浏览器素材](../../../agent_gateway/extensions_v2/docs/specs/S_06_local-browser-bridge.md)与
[文件传输](../../../agent_gateway/extensions_v2/docs/specs/S_10_application-settings.md)契约。

## 实施

下载只在链接参数下准备目录链接，非法包名独立测试。素材分普通和含链接两组，链接在派发前创建，
两组都通过 `ui.ready` 校验素材、私有路径和来源，完成拒绝断言后才记录成功 URL 并通过 ASGI 核对内容和响应头。
三处测试共用 `_symlinks.py`，仅创建真实链接时的 Windows 1314 可跳过，不按平台整体跳过。
根因见[故障记录](../bugfix/extensions_v2/B_20261229_2217_extension-symlink-fixtures.md)。

## 验证

Windows、Python 3.14.0、锁定 agent-core `386ec4188`；基线 `306231b8a` 与其上本项差异。
执行 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rs`：

- `tests/unit_tests/gateway/extensions_v2/` 下上述三个测试文件，基线 71 通过、9 失败、1 跳过。
  候选两轮各 78 通过、4 跳过、1 失败，分别是上传限额和重载时的既有错误码竞态。
- 单独运行变更的五个测试函数，六种普通下载、普通素材和非法包名均通过，四个真实链接场景因 1314 跳过。
  另以局部替身核实文件与目录参数透传，文件已存在、普通权限错误、其他系统错误及未实现异常均原样抛出。
- 整个扩展单测目录：基线 1232 通过、10 失败、1 跳过，候选 1240 通过、1 失败、4 跳过。
  两边均出现上传准备时 `BAD_REQUEST` 与 `TARGET_INACTIVE` 不符。另在基线用独立临时目录直接运行
  并发限额测试函数 180 次，4 次复现同一断言失败。基线及组合对照使用 `--tb=line`。
- 单独临时工作树仅叠加 `45ba76617` 的 `transfers.py` 生产差异后，扩展目录 1241 通过、4 跳过。
  该上传修复不在本项中，组合结果不代替独立候选结果。

未验证有链接权限的机器、外部 AgentServer 或全仓。修改链接准备、派发或路径校验时需在有权限的平台复跑。
