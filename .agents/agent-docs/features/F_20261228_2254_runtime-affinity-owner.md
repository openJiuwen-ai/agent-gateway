---
id: F_20261228_2254_runtime-affinity-owner
title: Runtime 流保活按当前实例续期
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/delegated]
files:
  - agent_gateway/southbound/orchestration/delegated/client.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
designs: []
design_note: 仅在委托客户端内落实断开时回收保活的既有职责，不改消息、路由、重试和团队终态契约。
---

# Runtime 流保活按当前实例续期

## 决策

`disconnect()` 清空登记表、取消并等待保活任务。普通流和团队延迟处理原先各自判断是否开启保活，
没有检查断开状态。现在由 `_acquire_stream_keepalive` 统一判断客户端是否连接且开启了周期保活。
没有取得引用时无需归还，也不登记团队占用。

`_stream_with_touch` 收到 `chat.processing_status_deferred` 时，只有当前登记的保活实例与本流持有的引用
相同，才能增加或刷新团队占用。该条件与释放时的实例检查对称。只检查连接状态或会话键，不能区分重连后
同键的新流。复用已有引用，不新增连接代号或每帧扫描，只有延迟处理帧需要额外查一次表。

## 验证与边界

2026-12-28，Windows、Python 3.14.0，基于 `develop` 的 `0165fd471`。
使用 `python -m pytest --no-cov -q -o log_cli=false` 运行 `tests/unit_tests/extensions/test_runtime*.py`
及 `tests/unit_tests/gateway/` 下的 `test_ag_ui_{dispatch,db_store}.py`、`test_runtime_client_assembly.py`、
`test_business_southbound_dispatch.py`、`test_southbound_{control,contracts,transport}.py`、
`extensions_v2/test_business_streams.py` 和 `test_message_handler_processing_status.py`。
基线 461 项通过，候选 464 项通过。依赖守卫含测试，基线外新增 0 处。
故障复现和回环对照见 [B_20261228_2254_runtime-affinity-owner](../bugfix/southbound/B_20261228_2254_runtime-affinity-owner.md)。

不改变在途请求是否继续发往 Pod、流结束时的单次 touch 或终态释放条件。未定义跨断开与重连的在途路由请求
如何处理，也未连接真实 Runtime 集群或 AgentServer。改动连接生命周期、流包装或共享引用时需重验。

## 2026-12-30 回归用例维护

路由已由委托客户端装配。生命周期用例通过同一函数级 fixture 注入路由替身，在替身上设置迟到响应、
模拟路由中断开并验证收尾 touch，不再依赖客户端保存路由的私有字段。生产代码和对外契约不变。
Windows、Python 3.14.0，基于 `develop` 的 `2616fd3d5`，生命周期文件 21 项通过；
按上文相同范围回归 17 个文件，471 项通过。含测试的依赖守卫无新增，未联调真实集群。
