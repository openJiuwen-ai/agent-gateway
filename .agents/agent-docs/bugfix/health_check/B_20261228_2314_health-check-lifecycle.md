---
id: B_20261228_2314_health-check-lifecycle
title: 探活热更新与启停交错后丢失任务句柄
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/health_check]
files:
  - agent_gateway/health_check/health_check.py
  - tests/unit_tests/gateway/test_health_check_service.py
designs: []
design_note: 修复探活服务实例内部的任务归属和配置切换时序。
---

# 探活热更新与启停交错后丢失任务句柄

## 复现与根因

在 `0165fd471` 上启动周期探活，用事件阻塞 `send_request` 的取消清理，
此时第一次更新已将 `_running` 改成假，仍在等待旧任务退出。
另一次停止也等待旧任务，先返回的更新重建循环，后返回的停止却将新句柄清空。
两次调用完成后观察到 `is_running()` 为真、`_task` 为空，并实际发出了第二次请求。
并发启动也可能替换仍待清理的句柄。只核对清理时的任务身份，无法阻止停机后重启。

第二次更新则把中间状态当作已停机，提前提交配置。用 Web 测试渠道绑定真实处理器和探活服务，
按顺序发起 `health_check.set_conf(first)` 和 `heartbeat.set_conf(second)`，记录写回参数与应答：
原版两次都写入 `second`，首次请求也收到 `second`；修复后分别写入并返回 `first`、`second`。
写回函数和南向请求使用替身，不代表真实文件或网络联调。

## 修复与回归

由[服务实例统一管理](../../features/F_20261228_2314_health-check-lifecycle.md)完整的停旧、配置切换和重启。
回归应观察实际请求是否结束、请求对应的目标和取消结果，而不只检查运行标志。
2026-12-28 在 Windows / Python 3.14 用相同的 `test_health_check_service.py` 对照：
旧实现原有 14 项通过，新增 5 项均失败；修复后 19 项通过。除以上三种交错外，
覆盖热更新调用方取消时保留原配置并重新探活、旧请求在收到取消后返回时仍投向原目标。
这里只验证服务公开入口的交错，不断言应用每次关闭 Web 时都会触发这一时序。
