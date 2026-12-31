---
id: B_20261229_1833_prewarm-stop-admission
title: 渠道预热停止后仍能登记工作或继续周期同步
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files: [agent_gateway/application/single.py, tests/unit_tests/gateway/test_application_assembly_contract.py]
designs: []
design_note: 同一宿主内完善已确认的预热任务归属，沿用开关、启停顺序及南向请求契约。
---

# 渠道预热停止后仍能登记工作或继续周期同步

## 现象与影响

开启预热后，Web 配置保存可能在 `AgentPrewarmSync.stop()` 返回后才收到重载成功应答。
`69a7830fe` 上，保存回调此时仍会登记延迟任务，随后向正在退出的客户端发送预热请求。
另外，周期请求收到取消后若正常返回，原循环会再等 60 秒，停止调用无法正常完成。

## 关联契约与根因

宿主应在停止 A2A 前收尾预热任务。首次启动周期任务之前 Web 已可能保存配置，
故不能用“周期任务不存在”区分尚未启动和已停止。原实现只取消一次任务快照，没有阻止迟到的调用。

## 修复与回归

同步器先停止接受任务，再取消并等待当前任务。重复停止等待同一批清理，不允许完成回调在
清理尚未结束时重启。停止后仍支持显式重启。没有改动配置保存或渠道调用方。
2026-12-29，新增三个用例由失败转为通过；正常保存、重启及首轮启动行为仍通过。
独立请求观察、进程验证和环境限制见[原实施记录的修订](../../features/F_20261224_1424_application-prewarm-lifecycle.md)。

## 遗留

客户端完全拒绝结束的情况不在本次修复范围内。重新设计等待上限时需同时验证停机顺序和迟到请求。
