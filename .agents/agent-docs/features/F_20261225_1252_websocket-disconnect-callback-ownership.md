---
id: F_20261225_1252_websocket-disconnect-callback-ownership
title: 南向 WebSocket 断连回调任务所有权
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files: [agent_gateway/southbound/data/websocket.py, tests/unit_tests/gateway/test_agent_client.py]
designs: []
design_note: 单组件内的生命周期归属修复，沿用现有断连通知契约，不涉及独立方案选择或跨模块装配，因此无需独立设计。
---

# 南向 WebSocket 断连回调任务所有权

## 关联依据

- 规约：[南向 WebSocket 连接规约](../specs/southbound/S_04_websocket-connection.md)。
- 日期：2026-12-25。
- 实际实施范围：`WebSocketConnection` 登记并清理由自己创建的断连通知任务，`disconnect()` 在返回前等待回调完成。

## 背景与决策

致命接收错误触发断连通知后，原实现只把协程交给 `asyncio.create_task()`，既不保存强引用，也不等待完成。任务可能被回收，连接清理也可能先返回；托管路由依赖该回调从连接池移除失效连接并安排重连或延迟清理，因此通知丢失会留下错误路由状态。

连接现在在任务创建后立即加入 `_disconnect_tasks`，完成时自行移除。`disconnect()` 先执行原有资源收尾，再循环等待集合中的任务，从而覆盖等待期间新派发的通知。等待时排除当前任务，使回调自身调用 `disconnect()` 时不会等待自己。没有事件循环时继续记录告警并放弃通知。

等待回调使用 `asyncio.shield` 隔离外层取消：调用方取消的是自己的等待，不应因此取消连接已经派发的池清理与重连收尾。没有让调用方自行保存任务：生产调用方只接触异步断连通知，不应了解通知任务的创建方式。也没有在断开时取消通知：通知承担从池中移除连接和安排恢复的收尾职责，取消会重现资源状态残留。没有增加超时：回调完成时间由具体业务决定，连接层无法选择安全的截止点；调用方仍应让自己的通知及时完成。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 回归前置 | 基线 `10d65190b39d842db9721083b503384737110609`，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_agent_client.py::test_disconnect_waits_for_owned_disconnect_callback --no-cov -q` | 失败：缺少 `_disconnect_tasks`，证明测试命中旧实现 | 无 |
| 2026-12-25 / 连接回归 | 候选工作区，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_agent_client.py tests/unit_tests/gateway/test_agent_cleanup_trace.py --no-cov -q` | 通过 54 项 | 未重复真实网络断连；使用连接回归替身与清理链路用例 |
| 2026-12-25 / 托管连接回归 | 同一候选，Windows，Python 3.14.0 | `python -m pytest tests/unit_tests/gateway/test_managed_websocket_pool.py tests/unit_tests/gateway/test_agent_preparation_trace.py tests/unit_tests/extensions/test_agentos_router.py --no-cov -q` | 通过 296 项；4 项失败 | 2 项缺当前环境中的 `openjiuwen.core.extension.conflicts`；2 项因 Windows 无符号链接权限失败，均不触及本次路径 |
| 2026-12-25 / 依赖守卫与差异检查 | 同一候选 | `python scripts/check_no_jiuwenswarm_import.py`；`git diff --check` | 守卫报告既有基线 6 处，无新增；差异检查通过 | 无 |

新增三个回归分别证明：外部 `disconnect()` 在慢断连通知完成前不会返回；断连通知自身调用 `disconnect()` 可以直接完成；取消外层等待不会取消通知任务。相关托管连接与清理测试证明原有池、重连和 delayed cleanup 流程保持可用。

## 验证结论与遗留

- 已证明：正常断开等待已派发通知，回调执行结束前外部断开保持未完成；通知重入断开不会自等待；取消外层等待不会取消通知；既有连接与托管路由回归没有新增失败。
- 未覆盖：没有真实 AgentServer 网络故障端到端复现；没有为单个通知设置执行时限。
- 已知遗留：业务通知若永久阻塞，`disconnect()` 也会保持等待。这是所有权收归后的明确边界，具体通知负责方必须约束自己的异步工作。

## 2026-12-30 修订：区分通知完成与登记移除

Refs #121。同一组件落实原有退出契约，沿用本记录和无独立设计的判断。`_drain_disconnect_tasks`
只等待其他未结束的任务，不再把完成回调尚未移除的任务当作运行中。没有清空登记集合或增加固定等待：
前者会漏掉仍需等待的通知，后者依赖调度顺序。仍由原回调移除登记，慢通知、重入和取消保护不变。
仅在断开时多检查一次每个候选任务的终态，正常转发无额外操作。
触发时序、同条件对照和重验要求见[故障记录](../bugfix/southbound/B_20261230_1329_websocket-callback-drain.md)。

Windows、Python 3.14.0、pytest 9.1.1，基线 `77a34a4bd` 305 项、候选 306 项全部通过。
执行 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf --durations=3`，
以下文件名均带 `test_` 前缀与 `.py` 后缀：

- `tests/unit_tests/gateway/`：`agent_client`、`agent_client_reconnect_headers`、`e2a_proxy_reconnect`、
  `e2a_proxy`、`e2a_proxy_trace`、`static_southbound_client`、`enterprise_static_dispatch`、
  `southbound_transport`、`managed_websocket_pool`、`gateway_transport_trace`、`agent_cleanup_trace`、`agent_preparation_trace`。
- `tests/unit_tests/extensions/`：`adx_router_network`。
- `tests/integration/gateway/`：`enterprise_static_network`、`link_tls_clients`、`gateway_message_trace`。

含测试的反向依赖守卫新增 0 处。未跑全仓或真实 AgentServer 联调。
