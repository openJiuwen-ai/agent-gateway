---
id: F_20261224_1936_cron-session-activity
title: Cron 会话忙态和取消清理共用活动任务筛选规则
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 仅统一调度器内已有的用户、会话和任务存活判断，不改公开接口、取消流程或数据形态。
---

# Cron 会话忙态和取消清理共用活动任务筛选规则

2026-12-24，Refs #121。首次记录本地执行会话的活动任务选择，不改变运行记录的初始化或持久化。

## 决策

Web 查询会话元数据时，`is_session_processing` 只需找到一个活动任务；MessageHandler 收到成功的整会话取消确认后，
`finish_cancelled_session_runs` 要清理该用户在该会话上的全部本地等待任务。原先两处各自解释 `_runs` 和 `_run_tasks`，
变更归属或终态判断时容易只改一处。现在 `_active_session_tasks` 统一过滤会话、用户、运行状态、结束时间和任务存活性。

查询仍在首个匹配处返回。取消先选出匹配任务，再发出取消请求并等待，保留原有 10 秒超时和异常。
不在共用筛选中排除当前任务：团队超时回调应避免自取消，但自身仍属于忙态。项目归档和任务删除的取消范围不同，不复用此规则。

## 验证

Windows，仓库 `.venv` Python 3.14，基线 `e498e1877`。原实现带新增测试运行 `-k cron_session_activity` 通过 2 项，
核对同名会话不同用户、同用户不同会话、终态和任务缺失、重复清理及当前任务保护。

`python -X utf8 -m pytest --no-cov -q -o log_cli=false --tb=line` 运行 `tests/unit_tests/gateway/` 下的
`test_cron_scheduler.py`、`test_app_web_handlers.py`、`test_message_handler_stream_cancel.py` 和
`tests/integration/gateway/test_agentos_cron_placement.py`。现装依赖缺 `openjiuwen.core.extension.conflicts`，
两侧均有 268 项失败。通过 `PYTHONPATH` 优先加载主仓钉住的 agent-core `c08d6f8a5`、agent-protocol `3d70ab8a9`
和 agent-runtime foundation `a359e1eac` 后，基线 700 项、候选 702 项全部通过。反向依赖守卫对照基线 6 处，新增 0 处。
未运行全仓或外部 AgentServer 联调；会话归属、运行状态或取消确认条件改变时需复测。
