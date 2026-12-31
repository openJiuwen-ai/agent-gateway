---
id: F_20261230_1300_managed-ws-retry-guard
title: 托管连接池在冷启动重试前复查建连尝试
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data, southbound/orchestration/managed]
files:
  - agent_gateway/southbound/data/managed_websocket.py
  - agent_gateway/southbound/orchestration/managed/client.py
  - tests/unit_tests/extensions/test_agentos_router.py
  - tests/unit_tests/gateway/test_managed_websocket_pool.py
designs: [D-20261230-1257-managed-ws-retry-guard]
---

# 托管连接池在冷启动重试前复查建连尝试

2026-12-30，Refs #121。按 `D-20261230-1257-managed-ws-retry-guard` 方案 A 实施，无设计偏差。
补充[托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)；沿用现有连接尝试、追踪和实例归属，
不替代[托管连接解耦](F_20261223_1552_adx-websocket-connection.md)的分层决策。

## 实施与取舍

`ManagedAgentClient` 把连接池传入的 `validate_attempt` 交还给握手重试循环。
从第二次尝试开始，分配连接前先在网络错误处理范围外等待校验。连接池在异步实例检查前后
核对同一尝试对象；实例当前性仍由 `AgentManager.is_current` 判断。原有等待者和发布前校验保留。
直接取消发起握手的任务可能取消流消费者，按实例 ID 匹配又不能识别同名替换，均未采用。

每次有效重试增加一次受实例表锁保护的查询，首次握手和发布校验额外复查一次尝试身份。
缓存命中及逐帧路径无新增校验。未引入额外任务或网络探测，未做性能压测。

## 验证

Windows、Python 3.14.0、pytest 9.1.1。基线 `77a34a4bd` 与本项工作树同环境，定向执行：

- `tests/unit_tests/gateway/` 的 `test_managed_websocket_pool.py`、`test_agent_preparation_trace.py`、
  `test_business_southbound_dispatch.py`、`test_channel_sync.py`；
- `tests/unit_tests/extensions/` 的 `test_agentos_router.py`、`test_agentos_fault_injection.py`、
  `test_adx_router.py`、`test_adx_router_network.py`、`test_adx_router_recovery.py`、
  `test_adx_trace_chain.py`、`test_southbound_route_contract.py`。

基线 562 通过，候选 566 通过。两侧同样五项工作区用例在创建符号链接时因 `WinError 1314` 失败。
含测试的反向依赖守卫无新增命中。V1 至 V3 的复现与对照见[故障记录](../bugfix/southbound/B_20261230_1300_managed-ws-retry-guard.md)。

未跑全仓或真实 ADX 集群和 AgentServer。未主动撤回已发握手或唤醒退避。调整重试循环、
连接尝试所有权、实例代次判断或握手异常分类时，重验关闭、替换及有效目标对照。
