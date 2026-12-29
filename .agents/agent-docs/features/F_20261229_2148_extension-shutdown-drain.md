---
id: F_20261229_2148_extension-shutdown-drain
title: 装配层等待扩展 CLI 与运行时分别完成停机
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [agent_gateway/extensions_v2/assembly.py, agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md, tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py]
designs: [D-20261229-2144-extension-shutdown-drain]
---

# 扩展停机分阶段收尾

2026-12-29，Refs #121。按[详细设计](../designs/active/D-20261229-2144-extension-shutdown-drain/design.md)
实施，无方向偏差。更新 [S_01 第 9 节](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)。
这是[安装回滚](F_20261228_2133_extension-install-rollback.md)之外的正常停机责任，
不接管 [CLI 内部排空](F_20261228_2205_cli-control-drain.md)。

## 决策

安装回滚和停机共用 `_wait_for_close`，每次保留一个关闭操作，分别取得操作错误和首次调用方取消。
回滚维持原降级策略。停机仍在锁内关闭 CLI，在锁外只关闭摘下的旧运行时，避免占用装配锁等待整个运行时。
只加 `finally` 无法抵御反复取消；也不能重新读取全局变量补救，原因见[故障记录](../bugfix/extensions_v2/B_20261229_2145_extension-shutdown-drain.md)。
每次停机至多增加两次受保护等待，无请求或逐帧工作。调用方取消不代表立即返回，仍要等组件自行结束。

## 验证

Windows、Python 3.14.0，`python -m pytest --no-cov -q -o log_cli=false`，以下文件在 `69a7830fe`
加本次差异及变基到 `306231b8a` 后各 159 项通过。两版之间未改扩展、CLI、依赖或上述生命周期测试：

- `tests/unit_tests/gateway/extensions_v2/` 下 `test_gateway_extension_runtime_lifecycle.py`、
  `test_gateway_transport_events.py`、`test_gateway_auth_points.py`、`test_gateway_request.py`、`test_management_sync.py`；
- `tests/unit_tests/common/test_extension_cli.py`、`tests/integration/gateway/test_extension_cli_lifecycle.py`
  和 `tests/integration/gateway/test_listener_tls.py`。

另在新基线上用真实 `LocalControl` 回环请求占住处理器，临时目录保存 CLI 记录。
停接后连续两次取消停机，放行后请求收到回执，记录和环境发布项撤销；运行时替身观察到锁已释放、
连接清空，调用方收到第一次取消。未接外部 AgentServer，未运行全仓。

运行时断言覆盖用户处理器计数、内部 ID 集合和存储解绑。原实现手动补调关闭时已见上游事件总线
拒绝部分 `ops.build` 反注册的警告，不将 ID 清空视作底层全部反注册成功。该行为不在装配关闭范围内。
变更装配锁、组件关闭逻辑或运行时绑定方式后需复验。
