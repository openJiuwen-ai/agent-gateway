---
id: F_20261230_1227_runtime-push-drain
title: Runtime 订阅准备和流式续租按操作收尾
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data, southbound/orchestration/delegated]
files:
  - agent_gateway/southbound/data/push_hub.py
  - agent_gateway/southbound/orchestration/delegated/client.py
  - tests/unit_tests/extensions/test_runtime_state_lifecycle.py
  - tests/unit_tests/gateway/test_southbound_transport.py
designs: [D-20261230-1219-runtime-push-drain]
---

# Runtime 订阅准备和流式续租按操作收尾

2026-12-30，Refs #121。按 `D-20261230-1219-runtime-push-drain` 方案 A 实施。
新决策只涉及委托模式的停机边界，不替代固定目标连接池或 HTTP 取消标记的既有决策。

检视复验：清理旧连接或等待保活退出时才发现断开，沿用未连接异常，避免误将调用任务标为已取消。
真实取消仍传播；两种路径均验证未发送业务请求、末次续租及消费任务状态。
见[规约](../specs/southbound/S_05_runtime-push-drain.md)及[故障记录](../bugfix/southbound/B_20261230_1227_runtime-push-drain.md)。

## 实施和取舍

`EndpointPushPool` 仍在当前任务中准备订阅，按任务登记操作。值为空表示可以取消；
开始回滚、清理旧连接或首次被池取消时才建立共享完成信号。操作最外层退出时移除登记并通知。
这样既保留已就绪地址的复用，也不把消费者后续处理纳入等待范围。

`DelegatedAgentClient` 负责停机期间登记流的末次续租，关闭推送池后等这些操作结束再释放自有资源。
初版仅保护回滚会使可重试的建连错误在断开后触发再次选址；按修订后的 V5 在流重试决策处检查连接状态。
按 V6 在订阅返回后再次检查客户端状态，防止旧保活退出期间放行发送。
正常运行时的重发条件、路由 ID、业务 ID 与借用资源的归属不变。与修订后设计无偏差。

未采用每次订阅另起任务：缓存命中也会增加调度，且子任务完成不能证明调用方恢复时仍可发送。
原集合改为字典，准备结束多了池和客户端各一次状态检查，正常流结束多一次协程调用及状态判断；
未增加逐帧处理、网络调用或缓存命中时的任务创建。未做性能压测。

## 行为证据

Windows、Python 3.14.0、pytest 9.1.1，基线 `77a34a4bd` 与本项工作树同环境。

- `tests/unit_tests/extensions/` 的 `test_runtime_*.py`、`test_southbound_route_contract.py`、
  `test_push_terminated_wire.py`，以及 `tests/unit_tests/gateway/` 的 `test_southbound_transport.py`、
  `test_southbound_control.py`、`test_runtime_client_assembly.py` 和 `test_business_southbound_dispatch.py`：
  基线 392 通过，候选 398 通过；六个新增用例单独对旧实现均失败。反向依赖守卫含测试无新增命中。
- 经公开发送和扩展关停入口，以替身阻塞订阅回滚、末次续租及外层任务，单次和流式各 10 次。
  基线流式均等待外层任务，候选均在回滚和续租后独立完成；单次两侧均独立完成。
- 本机 HTTP/SSE 服务模拟 Runtime Manager 和 Pod，保留真实信封加工及客户端，替换鉴权且不启用 mTLS。
  收到 SSE 头但不发送就绪事件。流式各 5 次，对端均观察到断开，续租响应前控制面未关闭；
  阻塞外层取消处理时基线 0/5、候选 5/5 完成关停。单次两侧各 5/5 完成。两组均无 Pod 业务请求。

未跑全仓或外部集群，未联调真实 AgentServer、企业鉴权及 mTLS。路由上下文退出、调用任务归属、
关停顺序或 HTTP 客户端清理方式变化时，需重验上述交接和对端断开。

## 与保活代次保护的集成

变基到 `2616fd3d5` 时，主仓新合入的断开后迟到帧及选址中断测试在基线和候选均有三例
访问已移除的 `instance._route`，未进入请求路径。改为通过 `route_client` 构造参数共享同一测试替身，
保留真实路由选择、末次续租、重连和保活断言。`test_runtime_state_lifecycle.py` 在基线
18 通过、3 失败，适配后 24 项通过；未增加生产兼容字段。
