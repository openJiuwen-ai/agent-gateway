---
id: B_20261230_0002_team-store-reconnect-owner
title: 共享团队库并发超时导致重复建连并遗留未接管连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/db]
files: [agent_gateway/enterprise/db/team_store_actor.py, tests/unit_tests/enterprise/test_team_store_reconnect.py]
designs: [D-20261229-2359-team-store-reconnect-owner]
---

# 共享团队库并发超时导致重复建连并遗留未接管连接

## 复现与根因

在 `306231b8a` 用真实工厂和两个同步线程同时调用 `actor.call`。让两个操作都持有原连接，
收到取消后等待事件，暂不放行旧连接的 `disconnect`。两次调用均超时，第二次重连
在首次断开完成前就建好连接。放行后总计创建三个 handler，断开次数为 `[1, 0, 0]`，
中间的连接既不再被 actor 持有也未被断开。

专属线程只保证同步片段串行。原实现清空 `_handler` 后异步断开，第二次替换在这里进入时
跳过断开，直接初始化；如果来得更晚，还可能把已发布的新连接当作旧连接断开。

## 修复与回归

按关联设计记录操作开始时的连接，在原循环合并同一连接的替换并忽略已过期请求。
同条件候选探针中断开完成前没有新连接，放行后总计两个 handler，断开次数 `[1, 0]`，
两次调用仍报告超时，没有未接管的连接。

首批重叠、迟到、失败三项在改动前均失败。候选三项和取消等待者用例均通过，
另核实正常调用可以使用新连接、新一轮可继续替换。适用范围、测试环境和未覆盖项见
[实施记录](../../../features/F_20261230_0002_team-store-reconnect-owner.md)。
这是本模块的连接身份约束，不将其他模块的重试策略一并更改。
