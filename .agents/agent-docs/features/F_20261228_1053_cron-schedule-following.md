---
id: F_20261228_1053_cron-schedule-following
title: Cron 统一续排入口与事件分派收尾拆分实施记录
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 按已确认的调度器续排收敛与事件分派拆分方案实施，未在仓内另建独立设计提案。
---

# Cron 统一续排入口与事件分派收尾拆分实施记录

## 范围与边界

- 基线：前序事件准入拆分提交（`58664d96d`），即包含公共准入提取的上游后续本地提交。本次承接前一步保留的原两个续排代码段，新增 `_schedule_following(job)` 统一接管下一轮计算与本地异常处理，并将主动推荐 wake 分支原位提取为 `_handle_proactive_wake(job, ev)`，使 `_handle_event` 收敛到 150 行以内。
- 不改触发时机：主动推荐 wake 在原执行收尾处调用一次 `_schedule_following` 后结束分支；普通 push 在通过 `_push_allowed` 门禁且 `_on_push` 正常返回后，依次判断 `delete_after_run`（标记过期，普通任务同时停用并先改内存再写库，写失败仅告警后返回）、主动推荐模式（直接返回），其余才调用 `_schedule_following`。`push_update`、补发、门禁失败分支均不续排，手动触发不新增豁免。`_on_wake`、`_run_agent`、团队流与空闲恢复、`_push_to_targets` 等执行投递方法未改动。

## 实现要点

- `_schedule_following` 先判断 `_use_db_schedule()`：DB 路径仅 `await self.reload()` 后返回，位于本地 `try` 之外，异常直接向调用方传播，不追加第二次推进。本地路径第一次 `_now_fn()` 传给 `_compute_next_run`，第二次独立 `_now_fn()` 与 `push_dt` 比较，未来则先排 wake 再排 push，不合并时钟读取；成功入堆仍由 `_schedule_event` 自行处理近到期时钟读取。
- 本地已到期分支按 `mode == "proactive.tick"` 区分写入字段：普通任务同时置内存与写库 `enabled=False, expired=True`，主动推荐只置 `expired=True` 且不改 `enabled`；该写库位于外层 `try` 内，写失败不回滚内存，进入外层异常分支。外层捕获普通 `Exception`（不捕获 `CancelledError`），属于无下一次表达式异常时在独立 `try` 内按同一字段规则尝试写库、二次失败只记告警，其他异常保留原有 `after push` / `after proactive.tick` 日志文本。
- `_handle_proactive_wake` 为原主动推荐 wake 分支的原位搬迁（认领、禁用与手动豁免、运行态创建、请求与结果记录、手动失败提示均不变），仅将末尾续排替换为 `await self._schedule_following(job)`。`_handle_event` 保留前缀准入、主动推荐分流、存在性复查与路由重建、普通 wake/push/补发分派，不含任何空方法或临时路由表。

## 验证结果

- 环境准备：运行中曾因并行执行 `uv add/remove` 与 pytest 导致测试依赖被临时同步移除；随后统一执行 `uv sync --frozen --python 3.11 --group dev --extra test` 恢复锁定环境（`uv.lock` 未变），全部最终分组均在恢复后的干净锁定环境下串行重跑通过。
- 基线与先验断言：当前基线（前序准入提取提交）实测 B 219 passed（305 deselected）、D 240 passed、E 20 passed、G 106 passed、Trace 3 passed、core 749 passed（初次基线 G 有 4 个 `redis` 模块缺失失败，补齐 `--extra test` 后归零）。其中 2 个原行为测试（本地已到期字段差异与写失败不重排、DB reload 异常向外传播）先在生产代码修改前在基线运行通过。
- 改造后本期分组（返回码均 0、无失败无跳过）：B 219 passed（305 deselected）、D 244 passed（基线 240，净增 4 个新用例）、E 20 passed、G 106 passed、Trace 3 passed、core 753 passed（基线 749，净增 4）。新增用例同时验证 `_schedule_following` 局部调用次数（普通 push、手动 push、推荐 wake 各 1 次；门禁失败、`delete_after_run`、推荐 push、补发均 0 次；DB 模式仅 reload 一次）与未来下一轮两次独立取时、先 wake 后 push 入堆顺序。既有企业团队 Web 空闲确认/审批恢复、活动会话取消范围、早到迟到与追踪用例均包含在 D、G、Trace 中原样通过。
- 长度与静态检查：`_handle_event` 定义跨度 122 行（有效代码 99 行），`_handle_proactive_wake` 81 行（有效 73），`_schedule_following` 39 行（有效 39），均不超过 150 行；import 顺序检查违规 0。隔离 `uvx` 环境 basedpyright error 级同参数对比：HEAD 63 errors、候选 52 errors（净减 11 条原内联代码 Optional 成员访问告警；原 `_compute_next_run` 的 1 条 Optional 实参告警随提取平移到 `_schedule_following` 调用处，签名保留 `CronJob` 不变）。`pyproject.toml`/`uv.lock` 无残留修改。
- 未执行项：三种真实部署形态的预发布集群验收与滚动升级验证属于发布前独立环节，本次未执行。
