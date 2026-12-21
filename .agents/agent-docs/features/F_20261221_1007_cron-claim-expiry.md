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
design_note: 仅调整调度器进程内的到期索引，认领、推送和补发规则不变。
---

# 定时任务按补发截止时间回收认领记录

2026-12-21，Refs #121。首次记录 `CronSchedulerService` 的认领回收索引决策。

## 决策

原先每次认领都扫描全表，即使没有记录过期。不同任务可提前不同时长唤醒，
不能按认领顺序清理。保留字典判断本机推送资格，用最小堆定位最早的截止时间。
仍在认领前清理，等于截止时间时仍可补发，不增加定时器，也不修改数据库认领逻辑。

同一截止时间的重复认领不重复入堆。无法解析推送时间的记录可续期，出堆时核对字典中的
最新截止时间，因此堆与字典不保持等长；清理时若失效条目多于有效条目则重建堆。代价是
额外的线性索引空间，集中到期时仍需逐条出堆。

## 验证

Windows / Python 3.14，基线 `40f23a8a8`。用 `python -m pytest --no-cov -q` 运行
`tests/unit_tests/gateway/` 下的 `test_cron_claimed_run_retention.py`、`test_cron_db_claims.py`、
`test_cron_scheduler.py` 和 `test_message_handler_cron_push.py`，基线 251 项、本次 254 项通过。
覆盖乱序和同时到期、截止边界、重复认领、续期及索引回收。未运行全仓测试或真实集群测试。
检视后补充断言，确认频繁续期后堆长度大于字典长度，同时仍受重建阈值约束。

固定随机种子 121，混合长短提前量、重复认领、续期和时钟回拨，10,000 次认领后逐步对照，
两版字典始终一致。固定时钟，从空表连续认领 5,000 个推送时间相同的不同任务，
5 轮中位耗时由 154.52 ms 降至 2.63 ms。仅测进程内 `_claim_run_id`，不含数据库或消息投递。
