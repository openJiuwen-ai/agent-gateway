---
id: F_20261230_0002_team-store-reconnect-owner
title: 共享团队库按原连接身份登记唯一重连任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [enterprise/db]
files: [agent_gateway/enterprise/db/team_store_actor.py, tests/unit_tests/enterprise/test_team_store_reconnect.py]
designs: [D-20261229-2359-team-store-reconnect-owner]
---

# 共享团队库按原连接身份登记唯一重连任务

## 实施与决策

本项处理多个已放弃调用竞争同一连接的情况，沿用设计 A，无目标偏差。没有单独的重连 spec，
依据是 `TeamStoreActor` 的专属循环约束。它不替代启动清理或超时分类决策。

- `call` 在库线程用一个快照同时记录任务和开始时的连接。普通调用不增加锁、数据库访问或调度；
  取消仍只发给本次任务。没有连接快照的超时调用不能发起替换。
- `_replace_if_current` 在库线程内核对身份。先找相同旧连接的在途任务，避免因断开期间
  `_handler` 为空漏掉等待者；没有在途任务时再和当前连接比较。检查和登记之间不让出循环。
- 等待者通过 `shield` 观察同一结果，只有执行替换的任务清除登记。只排队而不检查连接身份，
  会允许迟到请求关闭新连接。故障证据见 [B_20261230_0002_team-store-reconnect-owner](../bugfix/enterprise/db/B_20261230_0002_team-store-reconnect-owner.md)。

## 验证与限制

2026-12-30，Windows，Python 3.14.0、pytest 9.1.1、agent-core `386ec418`，对照
`306231b8a` 与本项工作树。测试使用真实线程、事件循环和数据库替身。

| 入口 | 结果 |
| --- | --- |
| `pytest --no-cov`：`tests/unit_tests/enterprise/` 的 `test_team*.py`、`test_quota*.py` 及 `tests/unit_tests/gateway/` 的 `test_team_store_policy_sql.py`、`test_team_route_binding.py`、`test_application_assembly_contract.py` | 基线已有 212 项通过，候选 216 项通过 |
| `test_team_store_reconnect.py` 在同一 pytest 进程重复收集列表 40 次 | 160 次通过，含迟到、重叠、失败和取消等待者 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` | 两侧非零，均为原有 5 个 workspace 引用及 1 个测试文件解析异常 |

2026-12-30 补验：与启动回滚和等待分类的本地候选（`72a17c202`、`24dc525ae`）组合时，
原测试直接模拟 `_init()`，未体现其返回值变化，断言通过但成功场景出现解包错误日志。
改为替换数据库驱动、保留真实初始化，并检查成功场景无重连错误日志。三个原始回归在基线
仍全部失败；更新后的用例重复 40 轮通过。临时目录只组合生产代码与测试，保留两处等待判定
和任务连接快照，同范围 230 项通过，不代表单个分支已包含其他候选或已合入。

未联调外部数据库或企业集群。重连资格按操作入口确定，不保证跨多个事务的业务回调
始终使用同一连接，不恢复已经失败的重连，不重放查询。连接共享方式、重连触发条件或
替换任务的创建方式变化时需复验上述并发时序。
