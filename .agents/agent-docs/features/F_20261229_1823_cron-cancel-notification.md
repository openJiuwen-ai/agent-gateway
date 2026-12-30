---
id: F_20261229_1823_cron-cancel-notification
title: Cron 取消收尾与可选 Web 提示分离
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [cron]
files: [agent_gateway/cron/scheduler.py, tests/unit_tests/gateway/test_cron_scheduler.py]
designs: []
design_note: 调度器内部还原既有取消语义，不改变通知开关、公开接口、事件或存储契约。
---

# Cron 取消收尾与可选 Web 提示分离

## 关联依据与决策归属

2026-12-29。`test_lifecycle_cancel_does_not_persist_a_failure` 约束生命周期取消不能生成模型失败。
本次只处理执行任务的取消分类与状态提示，不改变[辅助任务托管](F_20261225_1234_cron-scheduler-background-task-ownership.md)
或[重载时对已删除任务的处理](F_20261226_1601_cron-scheduler-reload-planning.md)。
[启动迁移规约](../specs/runtime/S_01_cron-store-capabilities.md)不涉及此处。无独立设计或设计偏差。

## 实际实现与开发决策

`_on_wake` 创建的运行任务捕获取消后同步记下取消事实，仍按原约定保留内存中的 `failed` 和 `cancelled`，
清除活跃标记并收尾已登记的后台流。此时是否写失败历史、发错误消息、排入补发都不依赖存储。
只有 `_notify_web_run` 真要发出取消提示时才需要确认任务还在。非 Web、提示关闭或调度器停止时不查，
任务已删除或查不到时不发。查询异常仅记录类型，不取代原取消。

没有改动调度、远端中断和停机顺序。单纯提前取消任务仍不能保证存储读取成功，也不能避免无消费者的读取。
复现因果见[故障记录](../bugfix/cron/B_20261229_1823_cron-cancel-notification.md)。

## 实际执行与证据

2026-12-29，`69a7830fe` 与本次候选，Windows、Python 3.14.0、pytest 9.1.1。
Runtime Foundation `a359e1eac`、E2A `3d70ab8a9` 与锁定版本一致；agent-core `4b98e7482` 和
security-mask `ea2aea1b2` 不同于锁定的 `386ec4188` 和 `40cc6de26`。

| 入口和条件 | 基线 | 候选 |
| --- | --- | --- |
| `test_cron_scheduler.py -k "lifecycle_cancel_does_not or shutdown_does_not_reopen_etcd or cancelled_run_only_notifies"`，两侧执行相同用例并核对调度器加载路径 | 5 失败、2 通过 | 7 通过，含 5 个新增用例。启用提示时仅任务仍存在才发 `finished` |
| 阻塞 Web 流开始后令 `get_job` 抛 `OSError` 并取消，检查 AgentServer 请求、消息和队列 | 读 1 次；抛 `OSError`，各产生一次历史写入请求、`chat.error` 和 `push_update` | 读 0 次；抛 `CancelledError`，三者均无 |
| 本机 `asyncio.start_server` 保持 HTTP 连接，实际 `EtcdCronJobStore` 预读一次，模拟 AgentServer 流阻塞后 `stop()`，等待运行任务结束再核对请求 | 2 次 `POST /v3/kv/range`，测试清理前观察到 1 次 EOF | 1 次请求、1 次 EOF；停机未再创建连接 |
| 冷启动 `pytest --no-cov`，`gateway/test_cron_*.py`、Cron 推送、钉钉路由、吊销清理、公共 etcd 客户端及团队完成判定 | 802 通过、1 失败 | 807 通过、同一失败 |
| `test_gateway_transport_trace.py::test_cron_traces_only_the_executed_chat` 与 `test_gateway_shutdown_contract.py` | 未另跑 | 7 通过 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` | 6 处 | 相同：Web `workspace.py` 五处反向依赖和 `test_channel_manager_file_fanout.py` 一处解析错误 |

## 验证结论与已知遗留

已验证取消传播、外部请求、消息、补发队列及回环连接，未发现新增回归。`test_reload_ghost_remote_cancel_tracked_without_blocking_reload`
在两侧组合及单独执行均于 `started.is_set()` 失败；其测试任务为 `asyncio.sleep`，
不经过本次修改的运行协程。未修改该断言。没有全仓、真实 etcd、Redis 集群或 AgentServer 联调，
未证明远端实际持久化结果。若重新开启状态提示、切换存储实现或调整关停顺序，需重验取消及查库异常分支。
