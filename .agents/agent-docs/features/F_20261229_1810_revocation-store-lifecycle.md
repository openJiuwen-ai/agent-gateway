---
id: F_20261229_1810_revocation-store-lifecycle
title: AgentOS 吊销订阅快照客户端生命周期实施记录
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/assembly.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py
designs: [D-20261229-1759-revocation-store-lifecycle]
design_note: null
---

# AgentOS 吊销订阅快照客户端生命周期实施记录

## 关联依据

- 2026-12-29，按[生命周期设计](../designs/active/D-20261229-1759-revocation-store-lifecycle/design.md)方案 A 实施。
- [订阅规约](../specs/agentos/S_02_auth_revocation_subscription.md) 4.2h：仅装配路径接管自建存储，不改变订阅协议。
- [故障记录](../bugfix/agentos/B_20261229_1810_revocation-store-lifecycle.md)记录未关闭客户端的复现条件。

## 决策归属与关系

补充[原订阅实施记录](F_20261210_1341_agentos_auth_revocation_subscription.md)的 PR9。
一轮 Watch 的响应归该轮，跨轮复用的 KV 客户端归创建它的运行时。原有部署判断、就绪条件、
暂停和清理执行器的职责不变。独立订阅的停止与再启动规则不适用于已终止的整套运行时。

## 实际实现与开发决策

`application/services.py` 在装配回滚表和 `GatewayServices.stop()` 中都使用运行时的 `stop()`；
`run_single` 在监听前等待 `start()`。这三个入口无需分别判断存储类型。工厂通过 `_from_endpoints`
创建专用 `_RuntimeStore`；直接构造时只借用存储，即使其具体类型相同也不接管。

`stop()` 先标记终止，再停止订阅、收尾执行器，最后在 `finally` 中等待一次共享关闭。
快照请求前后及开流前检查终止状态，防止超出订阅停止时限的读取触发新一轮。等待者超时或被取消
不会取消关闭任务；关闭异常只记类型。工厂路径启动异常、取消或未就绪时回滚，保留原始失败。
借用路径仍直接传播启动超时清理时的异常。无需在请求转发路径添加判断。

## 与设计的偏差

无。自建运行时终止后再启动抛出 `asyncio.InvalidStateError`，调用方需重新装配。

## 实际执行与证据

2026-12-29，基线 `69a7830fe` 与本次候选，Windows、Python 3.14.0、pytest 9.1.1。
Runtime Foundation `a359e1eac`、E2A `3d70ab8a9` 与锁定版本相符；agent-core `4b98e7482`、
security-mask `ea2aea1b2` 与锁定的 `386ec4188`、`40cc6de26` 不同。未放宽告警策略。

| 验证 | 执行入口与对照 | 实际观察与限制 |
| --- | --- | --- |
| V1 至 V4 | `pytest --no-cov tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py -k "owned_store or injected_etcd_store or injected_store_timeout"`；基线用 `--import-mode=importlib` 加载相同测试，核对实现路径 | 基线 8 失败、3 通过，候选 11 通过。首次 503 后重连共两次 range，一次创建和关闭；未启动回滚不创建客户端；外部 KV 不代关。覆盖迟到快照、并发等待、等待者取消、超时及启动与执行器同时失败 |
| V1、V2 回环 | `asyncio.start_server` 监听本机随机端口，真实 KV 客户端向 `/v3/kv/range` 发 POST，返回含 revision 5 的 200 或 503，保持连接。Watch 用测试流，重试间隔 10 秒，启动上限 3 秒 | 每种情形均收到一次请求，在正常停止或启动失败后、再次停止前 1 秒内服务端读到 EOF。首次探查的 0.42 秒上限不足以覆盖初始化，未作为结果。非真实集群 |
| V5 | `test_agentos_auth_revocation_*.py` 单测、两个 Web 闸门、`test_agentos_auth_revocation_watch_wire.py`、`test_etcd_client.py` 和 `test_application_assembly_contract.py` 中 Web 接线、监听次序、两种回滚与关闭次序 | 冷启动 314 通过（含上述 11 项），另 3 项隔离。未跑全仓 |
| 基线对照 | `test_a_record_that_arrives_again_closes_the_account_once_more`、`test_work_for_one_key_never_runs_twice_at_the_same_time`、`test_asking_again_and_again_still_runs_once_more` 各用独立子进程 | 两侧三项均超出各自 12 秒上限，不计通过，未修改后台清理任务 |
| 依赖边界 | `python scripts/check_no_jiuwenswarm_import.py --include-tests` | 两侧均未通过：Web `workspace.py` 五处反向依赖及 `test_channel_manager_file_fanout.py` 一处解析错误，未新增命中 |

## 验证结论

已验证装配、重连、终止和回滚对快照客户端的影响。连接断开有独立服务端观察；关闭失败或超时
只证明有界等待及可观测性，不证明释放成功。同步了 4.2h、原实施记录及中英文架构说明。

## 已知遗留

未联调真实 etcd、管理面与 AgentServer；变更 KV 惰性分配、Watch 传输或停止顺序后须重跑上述用例，
并在锁定依赖和真实集群复核重连、停止及连接数。事件循环退出后不能保证未完成的关闭任务继续执行。
