---
id: F_20261230_1252_managed-client-shutdown
title: 托管客户端按阶段共享断开与最终关停
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/managed, extensions/adx, extensions/agentos/agentos_router]
files:
  - agent_gateway/southbound/orchestration/managed/client.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/extensions/agentos/agentos_router/extension.py
  - tests/unit_tests/extensions/test_adx_router.py
  - tests/unit_tests/extensions/test_adx_router_network.py
  - tests/unit_tests/extensions/test_agentos_router.py
designs: [D-20261230-1247-managed-client-shutdown]
---

# 托管客户端按阶段共享断开与最终关停

2026-12-30，Refs #121。按 `D-20261230-1247-managed-client-shutdown` 方案 A 实施，无设计偏差。
补充[托管客户端资源边界](../specs/southbound/S_02_adx-managed-client.md)，不替代连接池的实例失效和重建策略。
取消时的故障及独立探针见[故障记录](../bugfix/southbound/B_20261230_1252_managed-client-shutdown.md)。

## 职责与取舍

`ManagedAgentClient` 在首次让出执行权前撤销就绪并登记断开任务，最终关停另用一个任务等待断开，
再调用 `_close_resources`。扩展移除自己的关闭标记。ADX 将控制端兜底关闭移到最终清理内部，
避免外层调用被取消时先释放资源。保留既有控制端断开和最终兜底两处幂等关闭，不要求认证器实现关闭方法。

`asyncio.shield` 只保护客户端持有的清理任务；它们不进入清理对象集合。完成回调读取异常，
仍由正常等待者观察结果。断开结束后，普通重复断开为空操作；最终关停保留结果，失败也不重放清理。
连接前后比较断开任务和最终关停状态，避免旧连接操作恢复就绪。只保护单个 WebSocket 不能覆盖后续资源。
额外开销为每轮断开及每个客户端最终关停各一个任务及等待开销，业务转发和逐帧路径不变。未压测。

## 行为证据

Windows，Python 3.14.0，pytest 9.1.1。基线 `77a34a4bd` 与本项工作树同环境，两组分别执行：

- `tests/unit_tests/extensions/` 下的 `test_agentos_{router,router_max_instances,fault_injection,ssh_relay,handshake_identity}.py`、
  `test_adx_{router,router_network,router_recovery,ssh_relay}.py`、`test_southbound_route_contract.py`，
  `tests/unit_tests/gateway/` 下的 `test_{adx_gateway_identity,managed_websocket_pool,channel_sync,business_southbound_dispatch}.py`
  及 `tests/integration/gateway/test_link_tls_clients.py`。基线 642 通过，候选 648 通过。
  两侧均有五项工作区用例因 `WinError 1314` 无法创建符号链接失败。
- `tests/unit_tests/extensions/test_adx_trace_chain.py`、`tests/unit_tests/gateway/test_application_assembly_contract.py`
  和 `test_agentos_startup_migration.py`：两侧均 125 通过，三项因符号链接不可用跳过。
  反向依赖守卫含测试无新增命中。

未跑全仓或真实 ADX、AgentServer、企业 IAM 联调。普通断开后的新一轮使用可复用的控制端替身，
不代表 ADX 能重建已关闭的 HTTP 客户端。未承诺撤销所有在途业务请求或终止阻塞的第三方清理。
修改控制端连接、后台任务归属、扩展停止顺序或连接缓存清理时，重验 V1 至 V4。
