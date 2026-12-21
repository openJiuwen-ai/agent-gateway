---
id: F_20261221_1007_cron-claim-expiry
title: 定时任务按补发截止时间回收认领记录
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/cron
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_claimed_run_retention.py
designs: []
design_note: 仅调整调度器进程内的到期索引；生产认领、推送和补发规则不变，非法私有输入显式失败。
---

# 定时任务按补发截止时间回收认领记录

2026-12-21，Refs #121。首次记录 `CronSchedulerService` 的认领回收索引决策。

## 决策

原先每次认领都扫描全表，即使没有记录过期。不同任务可提前不同时长唤醒，
不能按认领顺序清理。保留字典判断本机推送资格，用最小堆定位最早的截止时间。
仍在认领前清理，等于截止时间时仍可补发，不增加定时器，也不修改数据库认领逻辑。

生产入口 `trigger_run_now_info`、`_compute_next_run`、`_next_run_from_db` 都生成
`<job_id>:<push_ts>`，所有新事件只经 `_schedule_event` 进入调度。`_claim_run_id` 对形状
不符的 `run_id` 抛出 `ValueError`，不再用固定保留期兜底。合法记录的截止时间固定为
「push 时间 + 执行超时上界」，已认领的 `run_id` 幂等返回，因此字典与最小堆始终一一对应，
清理时无需核对失效项或重建索引。集中到期时仍需逐条出堆。

## 实施修订

首轮实现保留了无法解析 push 时间的 fallback，并用测试直接调用私有 `_claim_run_id`
构造 `manual` 续期场景。复核生产调用链后确认该场景不可达，且会让索引长度偏离认领表；
本轮删除 fallback、续期用例和堆重建阈值，改为拒绝非法输入并验证索引一一对应。

## 拒绝的方案

保留固定保留期并按阈值重建堆。该方案只服务不可达输入，却引入第二套过期语义和额外状态，
也使「每个认领恰好一个索引项」这一不变量无法成立。

## 验证

Windows / Python 3.14，基线 `40f23a8a8`。用 `python -m pytest --no-cov -q` 运行
`tests/unit_tests/gateway/` 下的 `test_cron_claimed_run_retention.py`、`test_cron_db_claims.py`、
`test_cron_scheduler.py` 和 `test_message_handler_cron_push.py`，基线 251 项、本次 253 项通过。
覆盖乱序和同时到期、截止边界、重复认领、非法输入拒绝、索引一一对应及到期清理。
未运行全仓测试或真实集群测试。首轮含非法 `run_id` 续期的随机对照不再作为当前版本证据。

固定时钟，从空表连续认领 5,000 个推送时间相同的不同任务，5 轮耗时为
12.06 / 2.50 / 2.39 / 2.40 / 2.42 ms，中位数 2.42 ms；首轮同口径基线为 154.52 ms。
仅测进程内 `_claim_run_id`，不含数据库或消息投递。
