---
id: F_20261229_2202_extension-build-lifetime
title: 扩展构建处理器随总线冻结，普通处理器仍逐项注销
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [agent_gateway/extensions_v2/bootstrap.py, agent_gateway/extensions_v2/runtime.py, agent_gateway/extensions_v2/assembly.py, tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py]
designs: [D-20261229-2156-extension-build-lifetime]
---

# 构建处理器的生命周期

2026-12-29，Refs #121。按[设计](../designs/active/D-20261229-2156-extension-build-lifetime/design.md)实施，无方向偏差。
修订 [S_01 第 9 节](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)并同步模块概览、架构及开发指南。

## 决策

`GatewayRuntime.start()` 依次消费构建与请求两组注册迭代器，各自逐项收下 ID。仅在构建成功后清空
`_pending_build_ids`，不再把这组处理器交给逐项注销逻辑。该边界比包加载完成更早。
普通处理器注销失败仍告警。[故障记录](../bugfix/extensions_v2/B_20261229_2158_extension-build-lifetime.md)
记录了两种错误清理范围的对照。既有[安装回滚](F_20261228_2133_extension-install-rollback.md)仍负责调用关闭入口。

旧 `bootstrap.register_handlers` 未从包导出，唯一仓内代码调用点已替换；直接引用该内部函数的仓外程序需迁移。
不改上游，也不主动删除其预置事件。旧总线仍被引用时，冻结的处理器随之保留。

## 行为证据

Windows、Python 3.14.0，`306231b8a` 与其上本项差异。通过 `PYTHONPATH` 加载锁定的 agent-core `386ec4188`。
`python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no`：

- 生命周期文件套用新测试，原实现 4 失败、9 通过，候选 13 通过。
- 定向 532 通过：`tests/unit_tests/gateway/extensions_v2/` 下生命周期、传输事件、鉴权点、请求、
  Handler Ops Builder、HTTP Fetch、UI Render、管理同步，加 `tests/unit_tests/common/test_extension_cli.py`
  与 `tests/integration/gateway/` 下 `test_extension_cli_lifecycle.py`、`test_listener_tls.py`。
- 扩大到该扩展单测目录全部文件及上述 CLI、TLS 文件：候选 1251 通过、11 失败、1 跳过；
  干净基线 1246 通过、11 失败、1 跳过。两边各 9 项受 Windows 创建符号链接权限影响，另 1 项因此跳过。
  候选在上传准备时重载、断连两例偶发返回 `BAD_REQUEST`，基线首次重现重载，另有一次包升级断言失败。
- 独立调用上传准备原测试函数，每次用新临时目录、事件循环和局部 monkeypatch，各场景 20 次。
  重载、断连、重绘的错误码不符次数：基线 3、6、0，候选 4、9、0。两边均可复现，不据此推断发生率。

未跑全仓或外部 AgentServer。变更事件总线冻结时点、WebUI 注册类别或装配顺序后需重新验证。
