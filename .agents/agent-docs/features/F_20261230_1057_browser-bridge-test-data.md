---
id: F_20261230_1057_browser-bridge-test-data
title: 浏览器桥单测统一从用例临时目录启动扩展运行时
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [tests/unit_tests/gateway/extensions_v2/test_gateway_browser_bridge.py]
designs: []
design_note: 复用已有测试配置，保留生产数据位置、应用激活和请求分派规则。
---

# 浏览器桥测试的宿主数据隔离

Refs #121。沿用 [F_16 第 8 节](../../../agent_gateway/extensions_v2/docs/features/F_16_layered-appearance-and-brand.md)
的测试目录处理原则。后续新增的空运行时场景不能直接复用已发布应用的 `_runtime`，
否则无法验证没有提供者时的回执。现在四处启动共用 `_start_empty_runtime`，
一次指定安装目录和数据目录，是否发布插件仍由原调用方决定。保留实际持久化和各用例的 `finally` 停机。

没有改变 [S_06](../../../agent_gateway/extensions_v2/docs/specs/S_06_local-browser-bridge.md)
的分派和 [S_08 第 5 节](../../../agent_gateway/extensions_v2/docs/specs/S_08_appearance.md) 的外观层级规则。
默认目录的访问对照见[故障记录](../bugfix/extensions_v2/B_20261230_1057_browser-bridge-test-data.md)。

Windows、Python 3.14.0、agent-core `386ec418`，基线 `2d97748fe` 加本项改动。
`python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests/gateway/extensions_v2/`
下 `test_gateway_{browser_bridge,application_presentation,appearance,application_settings,splash,application_assets,extension_runtime_lifecycle,request,ui_render}.py`、
`test_management_sync.py`，另加 `tests/unit_tests/common/test_extension_cli.py` 和
`tests/integration/gateway/test_{extension_cli_lifecycle,listener_tls}.py`，共 678 通过。
未运行全仓、真实浏览器或外部 AgentServer。宿主设置加载时点或发布写盘规则改变时需重验。
