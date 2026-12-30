---
id: B_20261229_2235_extension-conflict-retry-stop
title: 冲突重试在处理器释放后仍可刷新共享诊断
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2/management]
files: [agent_gateway/extensions_v2/management/registry.py, tests/unit_tests/gateway/extensions_v2/test_gateway_package_management.py]
designs: []
design_note: 修正同一管理器的后台任务关闭时点，不新增跨宿主契约。
---

# 冲突重试晚于处理器释放

2026-12-29，Refs #121。基线 `306231b8a`，为临时目录打开真实安装报告，安装缺少依赖的 Gateway 包。
将 `registry` 模块的退避等待替换为事件，待重试开始等待后调用 `runtime.shutdown()`，在 `browser.settle()`
暂停并唤醒重试。此时 `_stopping`、`_closed` 均为真，仍调用 `_scan_conflicts()`，走到更新本域诊断的路径。

## 根因和修复

原实现只在进入下一次退避前检查停止状态。`begin_shutdown` 标记停止后，`close` 要到运行时释放处理器、
清理浏览器之后才取消重试。在两个步骤之间，已经等待的任务可以恢复；独立 `close` 也未关闭调度入口。

在停机开始时就拒绝新的冲突重试，并取消、等待已有任务。独立关闭保留相同保障，不重新获取恢复任务可能持有的锁。
保留仍待处理的暂存候选和开启请求，后续启动可继续读取。回归证据见[实施记录](../../features/F_20261229_2235_extension-conflict-retry-stop.md)。
