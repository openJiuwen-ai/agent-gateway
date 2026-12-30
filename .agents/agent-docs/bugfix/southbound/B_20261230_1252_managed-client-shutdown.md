---
id: B_20261230_1252_managed-client-shutdown
title: 托管客户端关停等待被取消后遗留连接
type: B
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

# 托管客户端关停等待被取消后遗留连接

2026-12-30，本机复现。`ManagedWebSocketPool.close_all` 在锁内移出所有连接，再逐个关闭。
首次调用停在第一个连接时取消等待者，清理协程也随之退出。此时扩展和客户端都已标记关闭，
再次调用无法接手清理。ADX 在等待者的 `finally` 中提前关闭控制端，不能证明注册表和连接已经释放。

## 修复与反例

客户端持有独立的断开和最终关停任务，移除扩展的提前返回。只重置关闭标记不能找回已移出的连接，
也可能允许连接在旧任务尚未结束时重新启动。控制端和认证器最后清理必须跟随实际任务而非等待者。
见[规约](../../specs/southbound/S_02_adx-managed-client.md)。

## 回归

- 真实扩展装配、两个连接替身，阻塞首个断开，取消后再次调用，最后放行。普通断开和扩展关停各五轮：
  基线均提前返回，零个连接完成断开，注册表未关闭；候选均等待，两连接依序完成、注册表关闭一次。
- 六个新用例在旧实现均失败，候选均通过。本机 WSS 代理和模拟 E2A 服务下，两个用户先各发一次请求，
  取消首个等待者后再次等待普通断开或最终关停，检查两个底层连接的关闭码和控制端、注册表状态。
  另覆盖断开失败与扩展关停交错、首次连接前认证清理失败、重入、断开期间重连及迟到的连接返回。

验证范围和未覆盖项见[实施记录](../../features/F_20261230_1252_managed-client-shutdown.md)。
