---
id: F_20261229_1435_revocation-round-isolation
title: AgentOS 吊销订阅轮次隔离实施与决策归档
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/service.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_service.py
designs: [D-20261229-1429-revocation-round-isolation]
---

# AgentOS 吊销订阅轮次隔离实施与决策归档

## 关联依据与决策

2026-12-29，Refs #121。按 [D-20261229-1429-revocation-round-isolation](../designs/active/D-20261229-1429-revocation-round-isolation/design.md)
实施方案 A，同步 [S_02](../specs/agentos/S_02_auth_revocation_subscription.md) 第 2、5、7 章。
这是对[订阅首次实施](F_20261210_1341_agentos_auth_revocation_subscription.md)的独立补充：
主任务槽保证只有一个订阅循环，但不能保证超时的工作任务已退出。具体失效路径见[故障记录](../bugfix/agentos/B_20261229_1435_revocation-round-isolation.md)。

- `_run` 每轮新建 `_WatchRound`。读取、应用、监测共享本轮队列、屏障、计时和结束标志。
  到达时间按 FIFO 取队首，快照记录和实际 Watch 消息各对应一个时间，控制项没有时间戳。
- 结束先使旧轮失效。`_check_active` 在快照、流打开、消息读取和回调等返回点检查停止请求与该轮结束标志。
  两者不能合并为一个可重置的停止位：再次启动后旧任务仍须退出。取消中的任务迟到报错只记录任务名与异常类型。
- 继续限时等待，不把重连绑在回调何时返回上。保留订阅的修订号、账户标记、引用和沙箱去重；
  不重放已交给调用方的动作。没有设计方向偏差，未修改重连间隔算法。
- 沿 `RevocationRuntime` 的两个删除回调、就绪与暂停通知核对了清理和入口消费。
  分配按轮发生，检查按订阅消息或计时触发；未增加 Web 请求、转发帧上的锁、存储或 RPC。

## 验证与限制

Windows，Python 3.14.0，pytest 9.1.1，基线 `cbbb61efe` 与本分支工作区。沿用 Gateway 的
`gw-ag-ui-history-lookup/.venv`，`PYTHONPATH` 首项为被测工作树。Runtime Foundation `a359e1eac`、
E2A `3d70ab8a9`；本地 agent-core `4b98e7482`、security-mask `ea2aea1b2`，与基线锁定的
`386ec4188`、`40cc6de26` 不同。两侧环境相同，本项不使用新上游能力。

| 范围 | 入口与实测结果 |
| --- | --- |
| V1 至 V4 | 按故障记录从 `start/stop` 驱动；固定导入干净基线的 `service.py` 再运行候选的 8 项新用例，8 项失败；候选全部通过。 |
| V5 | `python -m pytest --no-cov -q -o log_cli=false` 选择 `tests/unit_tests/extensions/test_agentos_auth_revocation_*.py`、`tests/unit_tests/channel/` 的 `test_web_revocation_gate.py`、`test_web_proxy_revocation_gate.py` 和 `tests/integration/gateway/test_agentos_auth_revocation_watch_wire.py`，排除下述 3 项。基线分组 276 + 9 通过，候选 293 通过（含新增 8 项）。另跑 `tests/unit_tests/gateway/test_application_assembly_contract.py -k revocation`，候选 2 项通过。 |
| 依赖边界 | `python scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧均报 6 处：原有 `workspace.py` 5 处和 `test_channel_manager_file_fanout.py` 解析错误，无新增。 |

排除 `test_work_for_one_key_never_runs_twice_at_the_same_time`、`test_asking_again_and_again_still_runs_once_more`
和 `test_a_record_that_arrives_again_closes_the_account_once_more`。三项分别以独立 pytest 子进程运行，
基线与候选都超过 10 秒。另加 `faulthandler_timeout=4` 诊断时部分进程异常退出；基线关闭用例栈在
`BackgroundJobs.drain`。未改 `jobs.py`，不把这三项计为通过。

验证覆盖替身存储、真实订阅和 HTTP 回环，不含真实 etcd、管理面、集群及全仓测试。
回调内部副作用不受订阅控制；修改回调、传输、任务调度或依赖版本后需要重验对应时序与装配。
