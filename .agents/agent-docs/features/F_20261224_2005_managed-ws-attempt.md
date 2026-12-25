---
id: F_20261224_2005_managed-ws-attempt
title: 托管 WebSocket 建连结果与追踪归属一同登记和清理
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/southbound/data]
files:
  - agent_gateway/southbound/data/managed_websocket.py
  - tests/unit_tests/gateway/test_managed_websocket_pool.py
designs: []
design_note: 只合并连接池内部同一次建连的两份登记，不改变南向接口、重试、复用或关闭规则。
---

# 托管 WebSocket 建连结果与追踪归属一同登记和清理

2026-12-24，Refs #121。沿用[托管连接解耦](F_20261223_1552_adx-websocket-connection.md)的职责划分和
[ADX 托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)，本次只处理连接池内部的建连状态。

## 决策

同一实例可以在旧建连返回前被关闭并重新建连。等待者应关联本次发起者的追踪，不能只靠实例 ID 判断归属。
原先 `connecting` 与 `_traces` 需要在成功、失败、单实例关闭和停机时分别清理。
现在 `connecting` 每项用 `_ConnectionAttempt` 同时持有共享 Future 和可选追踪，移除一个条目即可释放两者的登记。
发布结果和失败清理仍核对记录身份，迟到的旧连接只关闭自身。取消等待者不取消共享建连。

不把追踪挂在已连接客户端上：后续复用不属于本次建连。路由层的实例准备追踪另有生命周期，仍由路由管理。
仓内生产调用方通过 `is_connecting` 查询状态，不读取登记值；包未导出这张表。

## 验证

Windows、仓库 `.venv` Python 3.14，基线 `804359f5c`，`PYTHONPATH` 优先加载仓库钉住的三个上游源码目录。
原实现带新增用例运行 `test_managed_websocket_pool.py`，4 项通过。事件控制单个关闭和全部关闭后同 ID 再建连，
检查旧等待者取消、迟到连接释放、新等待者取得正确连接和两代追踪链接。

`python -X utf8 -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests/gateway/` 下的
`test_managed_websocket_pool.py`、`test_agent_preparation_trace.py`、`test_agent_cleanup_trace.py` 及
`tests/unit_tests/extensions/` 下的 `test_adx_router_network.py`、`test_adx_trace_chain.py`、`test_agentos_router.py`。
原环境 OpenTelemetry 1.41.1 下 364 通过、3 失败，三项在干净基线均复现。优先加载锁定的 OpenTelemetry 1.45.2 后，
两侧重连追踪标志位用例均通过，候选 365 通过，仍有两项在创建符号链接时触发 `WinError 1314`，基线同样失败。
`tests/integration/gateway/test_link_tls_clients.py -k adx` 本地集成 2 项通过，反向导入守卫基线 6 处，新增 0 处。
未跑全仓或真实一体机联调。修改连接回收、等待者取消或追踪传播时需复验上述场景。
