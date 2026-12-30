---
id: F_20261230_1201_southbound-pool-retirement
title: 南向连接池持有等待取消后尚未结束的释放批次
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/connection_pool.py
  - tests/unit_tests/gateway/test_southbound_transport.py
  - tests/unit_tests/gateway/test_static_southbound_client.py
designs: [D-20261230-1155-southbound-pool-retirement]
---

# 南向连接池持有等待取消后尚未结束的释放批次

2026-12-30，Refs #121。实施 [D-20261230-1155-southbound-pool-retirement](../designs/active/D-20261230-1155-southbound-pool-retirement/design.md)。
这项决定补充[固定客户端规约](../specs/southbound/S_03_static-client.md)，不替代
[断连通知收尾](F_20261225_1252_websocket-disconnect-callback-ownership.md)。

## 实施与取舍

`StaticAgentClient.disconnect` 关闭传输，个人版恢复在重连前断开单个目标。
这两条路径在 `ConnectionPool._retire` 汇合。锁内移除条目，屏蔽等待者对批次的取消，
保留在建连接由工厂回滚、已建连接由断开函数释放的分工。所有目标结束后按原顺序报告首错。

调用者取消时不延长它的等待。池只在此时保存批次，并注册回调取回结果、按类型记录迟到的失败。
同一锁内后续操作等待该批结束，不重试或重报旧错误。否则固定连接可能在上一轮清理尚未结束时被重新使用。
没有在各上层分别保护断开，也没有改变业务请求的重试判定。无设计偏差。

每次 `get` 在原锁内增加一次空闲检查，无待清理批次时不让出事件循环。单目标断开增加一次任务调度，
全池仍并行释放。没有新增逐帧操作或网络请求。取消后的旧批次仍可能阻塞整个池，沿用原有锁粒度。

## 验证与限制

基线 `ce4c8f871` 与候选工作树，Windows / Python 3.14.0 / pytest 9.1.1。
`python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rsf --durations=6`：

- V1 至 V3：上述两份测试原有 30 项通过。增加 6 项后在未改生产代码时 5 败 1 过，
  保留原有多目标首错顺序；修改后 6 项通过。真实本机套接字的正反对照见[故障记录](../bugfix/southbound/B_20261230_1201_southbound-pool-retirement.md)。
- V4：`tests/unit_tests/gateway` 下文件名含 `southbound`、`agent_client` 的测试，
  `test_enterprise_static_dispatch.py`、`test_agent_preparation_trace.py`、`test_managed_websocket_pool.py`、
  `test_runtime_client_assembly.py`、`test_e2a_proxy*.py`，另加 `tests/integration/gateway/test_enterprise_static_network.py`，
  共 327 项通过，含上述新增用例。含测试的反向依赖守卫对比基线无新增。

未跑全仓、真实 AgentServer 或远程集群。底层释放自行失败、永久阻塞或事件循环强停时不保证释放成功。
变更连接对象复用、推送退出、恢复超时或池锁粒度时应重验。
