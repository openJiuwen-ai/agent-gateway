---
id: B_20261228_2156_assembly-rollback-cancellation
title: 扩展清理被取消截断服务装配回滚
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/services.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
designs: []
design_note: 恢复已有装配失败清理约束，未变更扩展协议。
---

# 扩展清理被取消截断服务装配回滚

## 现象与根因

2026-12-28，Windows、Python 3.14.0。基线 `974299ddd` 从 `assemble_services` 进入，
让健康检查启动失败，模拟扩展关闭时等待已取消的子任务。`_rollback_service_assembly` 只捕获
`Exception`，子任务的 `CancelledError` 取代了启动错误，记录止于 `extensions.shutdown`，
注册表关闭和重置、客户端断连、存储清理均未执行。回滚中调用方取消装配也会跳过剩余步骤。

## 决策与回归

取消来源由[装配回滚循环](../../features/F_20261228_2156_assembly-rollback-cancellation.md)判断。
不能只判断任务是否处于取消中：启动本身被取消时，进入清理前计数就可能非零。

`test_application_assembly_contract.py -k assembly_rollback` 中新增 3 项修改前均失败，修改后通过。
用装配替身、真实 asyncio 任务和事件分别验证原启动失败、原启动取消、回滚期间新取消的传播，
并断言最后四步的实际顺序。未对接外部扩展；单个扩展内部如何完成自己的清理不在本次保证范围。

## 2026-12-28 检视复现

`7962520d7` 只在收到 `CancelledError` 时检查取消增量。清理函数可能像 `stop_task` 一样吞掉取消，
也可能将它转换成普通异常；下一轮重取计数后就看不到这次取消了。在 `assemble_services` 回滚到
扩展关停时从调用方取消装配，两种情形均错误返回 `RuntimeError("health failed")`。
扩展回归用例的 `suppress` 和 `fail` 参数覆盖这两个出口，修订后均观察到任务已取消，且注册表关闭、
重置、客户端断开与存储清理按原顺序执行。`propagate` 参数另核对原取消消息。
