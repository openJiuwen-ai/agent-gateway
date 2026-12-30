---
id: B_20261229_1035_application-shutdown
title: 停机异常中断后续清理并覆盖原错
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files:
  - agent_gateway/application/single.py
  - agent_gateway/application/services.py
  - tests/unit_tests/gateway/test_application_shutdown.py
designs: [D-20261229-1014-application-shutdown]
---

# 停机异常中断后续清理并覆盖原错

## 现象与根因

2026-12-29，在 `cebfad786` 用真实装配入口和可控组件替身复现。旧实现用两段连续的 `await` 释放资源，
`finally` 只能保证进入清理，不能保证走完各步骤。首批 19 个停机用例在原实现上有 14 个失败：

- 转发停止抛错时没有执行扩展关闭、客户端断开和存储拆卸。转发处取消也会中断收尾，两个后台任务仍未结束。
- 吊销启动失败后更新器停止再失败，调用方只看到后一次异常。部署信息缺失时服务已交接却未进入清理区。
- 等待阶段已处理的协议错误在回收任务时被再次抛出，连 Web 卸载也被跳过；反之，清理中新到的退出请求不能阻止待执行的重启。

## 修复与复验

按关联设计保留每层资源归属，逐步隔离，等清理结束再传播结果。并行停止会破坏吊销与客户端顺序；
一律忽略错误则可能在关键清理失败时重启。执行器对每轮清理持有强引用，避免取消时放任任务在后台继续。

开发中追加事件等待器的对照：在其取消清理处阻塞后取消调用方，直接等待 `gather` 会让取消覆盖已选中的服务异常。
仅在已有异常向外传播时保留该异常，否则继续传播调用方取消。回归使用事件控制交错，断言原异常身份和等待任务终态。

当前保证及不适用情形见[停机规约](../../specs/application/S_01_application-shutdown.md)；
环境、测试结果和外部服务限制见[实施记录](../../features/F_20261229_1035_application-shutdown.md)。
