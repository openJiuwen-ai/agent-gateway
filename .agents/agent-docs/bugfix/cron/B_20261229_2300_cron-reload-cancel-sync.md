---
id: B_20261229_2300_cron-reload-cancel-sync
title: Cron 重载测试将远端取消已登记误判为已启动
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [cron]
files:
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 仅修正既有测试时序，不改变重载或任务托管契约。
---

# Cron 重载测试将远端取消已登记误判为已启动

## 现象与决策

`test_reload_ghost_remote_cancel_tracked_without_blocking_reload` 在 `reload()` 返回后立即检查
`started.is_set()`，在 Windows / Python 3.14.0 上失败。`_cancel_ghost_runs` 同步取消本地任务并登记
远端请求，但本轮重载可能在后台协程获得执行机会前返回。这符合[重载决策](../../features/F_20261226_1601_cron-scheduler-reload-planning.md)。

保留重载超时、返回时本地取消与清除、唯一受管任务及名称断言。等待启动事件后再确认任务仍受管且未结束，
放行并等待任务完成，检查自动移除。用事件保持本地任务在途。固定休眠不能证明启动；让生产重载等待远端则改变返回时机。

## 验证

2026-12-29，基线 `306231b8a` 与仅改上述用例的候选，使用相同环境及 agent-core `386ec418`。
执行 `pytest --no-cov tests/unit_tests/gateway/{test_redis_keys,test_cron*,test_ag_ui_assembly,test_app_web_handlers}.py tests/unit_tests/storage/test_ephemeral_contract.py`：
基线 1116 通过、仅此例失败，候选 1117 全过。

仓外重复调用候选用例 20 次均通过。分别模拟登记后立即移除、登记空操作、重载等待远端任务，
依次触发受管集合断言、启动超时、重载超时；各次清理后无其他待运行任务。使用真实调度器和临时文件存储，
远端取消由事件替身控制，未连接 AgentServer 或覆盖其他 Python 版本。任务托管或重载返回契约变化时重验。
