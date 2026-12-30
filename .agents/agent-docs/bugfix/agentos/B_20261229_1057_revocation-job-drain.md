---
id: B_20261229_1057_revocation-job-drain
title: 吊销清理等待已完成任务时占住事件循环
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/jobs.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_jobs.py
designs: [D-20261210-1341-agentos-auth-revocation]
---

# 吊销清理等待已完成任务时占住事件循环

2026-12-29，Windows、Python 3.14.0、`c958d3aaa`，运行 `tests/unit_tests/extensions/` 下的
`test_agentos_auth_revocation_close.py::test_a_record_that_arrives_again_closes_the_account_once_more`
和 `test_agentos_auth_revocation_jobs.py::test_work_for_one_key_never_runs_twice_at_the_same_time`。
两项分别用 `faulthandler.dump_traceback_later(8, exit=True)` 限制诊断进程，超时栈均在 `jobs.py:87` 的 `drain`。
仅依靠同一循环上的定时器无法打断这种忙循环。冷导入时的独立告警及运行参数见[实施记录](../../features/F_20261210_1341_agentos_auth_revocation_subscription.md)。

`submit` 登记任务后，只有完成回调 `_finished` 会移除登记、消费同键补跑请求。
任务可以已经返回而回调尚未运行。这时对全部已完成的任务调用 `gather` 可能同步结束，
`drain` 不断读到同一批任务，事件循环既不能执行完成回调，也无法推进外层关停超时。

全部已完成时让出一轮，等回调处理后重查。不能直接清空登记表或返回，否则同键补跑可能在 `drain` 返回后才开始。
还有在途任务时继续用 `gather`，保留取消传播。新增回归让工作在第一次调度就完成；
原实现同样在 8 秒后卡在 `drain`，修复后只补跑一次，重复等待不增加调用。另一条用例验证取消等待会取消在途工作。
