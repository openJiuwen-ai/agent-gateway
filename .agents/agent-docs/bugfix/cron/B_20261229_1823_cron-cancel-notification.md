---
id: B_20261229_1823_cron-cancel-notification
title: Cron 取消时查询存储导致错误写回或重开连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [cron]
files: [agent_gateway/cron/scheduler.py, tests/unit_tests/gateway/test_cron_scheduler.py]
designs: []
design_note: 单个调度器内修正取消分类对可选通知的依赖，复用已有生命周期契约。
---

# Cron 取消时查询存储导致错误写回或重开连接

## 现象与影响

`69a7830fe` 上取消已开始的执行任务时，即便 Web 状态提示已关闭，仍会查任务是否存在。
存储抛错时，原始取消被替换，收尾代码向 AgentServer 请求写入失败历史，并生成错误消息和补发事件。
调度器停止时已关闭的 etcd 存储还会因这次查询重新创建 HTTP 客户端。

## 关联契约与根因

`test_lifecycle_cancel_does_not_persist_a_failure` 要求生命周期取消不生成失败结果。
原实现先等待 `get_job()` 再设置取消标记，读取异常时 `finally` 看到的标记仍为假。
任务是否已删除只影响可选状态提示，不应参与取消分类。

## 修复决策与防错

先记录取消，再把存在性查询留给 Web 提示。提示未启用、渠道不适用或正在停机时不读；
任务不存在或读取异常时跳过提示，仍传播取消。仅调整关闭顺序不能解决运行期间存储不可用的问题。

## 回归证据与遗留

2026-12-29，同一组 7 个用例由 5 失败变为全部通过。回环服务收到的 range 请求从两次降至一次。
环境、消息对照、基线既有失败和未联调范围见[实施记录](../../features/F_20261229_1823_cron-cancel-notification.md)。
本次不改变 `stop()` 取消运行任务后不等待其全部退出的既有行为。
