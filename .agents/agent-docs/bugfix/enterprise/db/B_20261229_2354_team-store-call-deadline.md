---
id: B_20261229_2354_team-store-call-deadline
title: 团队库已结束的超时查询误触发断开和重连
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/db]
files: [agent_gateway/enterprise/db/team_store_actor.py, tests/unit_tests/enterprise/test_team_store_call_deadline.py]
designs: [D-20261229-2350-team-store-call-deadline]
---

# 团队库已结束的超时查询误触发断开和重连

## 现象与根因

2026-12-29 在 `306231b8a` 通过 `SharedTeamRouteBindingStore.get_by_session()` 调用真实 actor。
令 `fetch_one` 立即抛 `TimeoutError`，并令第二次连接失败。调用者收到等待 35 秒的错误，
原连接被断开一次，随后三次正常读取均在获取 handler 时失败，未执行查询。

`call` 用 `Future.result(timeout)` 同时等待和取值，已完成操作的 `TimeoutError` 被当成等待超时。
取消后又用 `result` 等宽限期，读到同一异常就误以为任务仍占用连接。
若任务本来超时、但在收到取消后以 `TimeoutError` 退出，同样触发第二处误判。

## 修复和回归

按关联设计在两个等待点分离终态判断与取值。候选在相同真实线程和数据库替身探针中返回
`driver timeout`，只初始化一次，未断开，随后三次查询都执行成功。此结果是避免错误重连，
不是恢复已经断开的连接。

`test_team_store_call_deadline.py` 在基线为 4 通过、2 失败，候选 6 通过。
覆盖正常返回、操作异常、取消和宽限期内不同退出方式，并用拒绝退出的任务确认仍触发一次替换。
未验证真实驱动和服务端故障。验收范围、版本和重验条件见
[实施记录](../../../features/F_20261229_2354_team-store-call-deadline.md)。
本次只约束团队库的同步等待入口，不新增通用超时策略。
