---
id: F_20261228_2156_assembly-rollback-cancellation
title: 服务装配回滚隔离清理项的取消
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/services.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
designs: []
design_note: 补齐应用装配内部已有的逐项回滚语义，不改变公开接口与正常停机顺序。
---

# 服务装配回滚隔离清理项的取消

2026-12-28，基于 `974299ddd`，Refs #121。

## 决策

`run_single` 取得完整服务图之前，只有 `assemble_services` 知道已登记的资源及释放顺序。
在原回滚循环中比较每项执行前后装配任务的取消请求数：等待已取消的子任务不会增加计数，
此时记录清理项名称并继续，最终由外层重新抛出原启动异常。新增的装配任务取消则在其余清理后传回。
不对所有 `CancelledError` 一律忽略，也不要求各插件分别识别装配任务的取消来源。

保持同一任务内顺序执行，不增加后台清理任务、不重试可能有副作用的失败项。仅保证后续已登记的
清理仍有机会执行，不保证被中断的清理本身完成，也不改变 `GatewayServices.stop()`。
这是装配失败路径的独立记录，非启动成功后的预热生命周期调整。无公开契约或专属 spec 变化。

## 验证

Windows、Python 3.14.0，`python -m pytest --no-cov`。装配、关停、主入口、启动生命周期、
启动回归、引导、可选渠道、运行时客户端及监听器 9 个单测文件共 276 通过、1 失败。
`test_gateway_main_contract.py:406` 在基线同样失败：Windows 虚拟环境启动器 PID 与持锁解释器
PID 不同。直接运行同版本基础解释器并保留虚拟环境依赖路径（含 win32）后，两侧该用例均通过。
`tests/integration/gateway/test_gateway_lifecycle_trace.py` 3 项通过；反向依赖守卫含测试新增 0。

新增场景及覆盖限制见[故障记录](../bugfix/application/B_20261228_2156_assembly-rollback-cancellation.md)。
未运行全仓或真实企业集群；更改启动阶段或回滚顺序后需重验。

## 2026-12-28 检视修订

补齐清理项正常返回或改抛普通异常的出口：在下一项重取基线前检查取消增量，保留首次装配取消。
清理项已经吞掉异常时只能恢复取消语义，不能还原原始消息。不调用 `uncancel()`，不改变调用方的取消计数。

基于 `7962520d7` 的修订在 Windows / Python 3.14.0、PR 锁定依赖下以 `python -m pytest --no-cov`
运行 `tests/unit_tests/gateway/test_application_assembly_contract.py`（61 项）及
`tests/integration/gateway/test_gateway_lifecycle_trace.py`（3 项），全部通过。未重跑全仓。
