---
id: B_20261229_2158_extension-build-lifetime
title: 正常停机误注销冻结处理器，注册中断却漏回滚
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [agent_gateway/extensions_v2/bootstrap.py, agent_gateway/extensions_v2/runtime.py, tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py]
designs: [D-20261229-2156-extension-build-lifetime]
---

# 内置处理器清理范围错误

2026-12-29，Refs #121。基线 `306231b8a`，agent-core `386ec4188`。
以临时目录启动 `GatewayRuntime`，发布测试包再停机。原生命周期用例只检查用户处理器计数，虽然通过，
却有 5 条 `ops.build handlers cannot change after build` 告警。

## 根因与决策

`bootstrap.register_handlers` 完成全部注册才返回单一列表。中途失败时，装配回滚拿不到先前的 ID；
构建成功后，列表又包含总线已冻结的构建处理器。`_started` 要到包加载之后才为真，不能作为冻结判据。
按[详细设计](../../designs/active/D-20261229-2156-extension-build-lifetime/design.md)
逐项交出 ID，`ops.build` 成功时结束这组 ID 的回滚责任；不按异常文案丢弃告警。

## 回归证据

`test_gateway_extension_runtime_lifecycle.py` 在真实总线公开方法上分别记录注册、尝试注销与成功返回。
原实现 13 项中 4 项失败：正常停机及构建后失败均多尝试 5 次；WebUI 注册和宿主请求处理器创建
分别中断时漏掉 2 个和 6 个 ID。构建本身失败时仍需回滚全部已注册项。
候选 13 项通过，包括普通注销失败仍告警且继续清理的对照。不能用运行时列表清空代替总线调用证据。
