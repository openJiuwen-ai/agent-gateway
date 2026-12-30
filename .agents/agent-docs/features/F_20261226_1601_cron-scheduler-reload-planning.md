---
id: F_20261226_1601_cron-scheduler-reload-planning
title: Cron 调度排期纯函数与重载职责拆分实施记录
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/planning.py
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 按已确认的调度排期与重载内部职责收敛方案实施，未在仓内另建独立设计提案。
---

# Cron 调度排期纯函数与重载职责拆分实施记录

## 关联依据与范围

- 基线：上游提交 `b97e541f076ccdae096006902b2ae85a3ee660dd`（已包含目录分层、控制器拆分、事件 wake 索引、辅助后台任务托管及执行追踪埋点）。
- 本次仅做排期时间转换收敛与 `CronSchedulerService.reload` 的内部职责拆分，新增顶层纯函数模块 `agent_gateway/cron/planning.py`。不改 `_handle_event`、`_claim_wake`、认领 SQL、推送门禁、续排触发点、执行协程、审批与追踪位置；`reload` 公开签名与对外调用时机不变。

## 决策归属与取舍

本记录承接控制器创建与更新拆分（`F_20261225_1618_cron-controller-input-preparation.md`）之后的调度器内部收敛第一步。核心取舍是只改变职责归属，不改变时钟读取口径、堆与索引的不变量或异常与副作用顺序。

- 时间转换单点复用：`planning.scheduled_times(job, push)` 只负责 `proactive.tick` 提前量为 0、其余任务 `max(0, int(wake_offset_seconds or 0))`、返回 `(push, push - offset, f"{job.id}:{int(push.timestamp())}")`。`_compute_next_run` 保留本地时区、croniter 字段顺序和 10 秒错过窗口及模块内 `_cron_next_push_dt` 调用点，取得非空 `push_dt` 后调用该纯函数；`_next_run_from_db` 保留 `next_run_at` 转换、缺失时 `ensure_job_next_run_at` 补算和空计划 `(None, None, "")` 分支，非空后调用同一纯函数。手动执行与预览路径不接入该转换。
- 队列保留判定与入队分离：`planning.keep_due` 只做纯布尔判断（kind 为 wake/push、`at_ts <= now_ts`、`job_id in global_ids`）。堆与 `_pending_wakes` 索引的修改留在调度器 `_retain_events`：先筛全局仍存在的 `push_update`，再读取第一次队列 `now_ts` 筛选到点 wake/push，同步清空堆和索引后复用原事件对象按原顺序调用 `_enqueue_event`，不直接 `heappush`、不重置 `_seq`，保持“补发在前、到点事件在后”的入堆顺序与日志。
- ghost 取消维持上游托管：`_cancel_ghost_runs` 为同步方法，仅原本在途且未完成的 `_run_tasks` 任务先 `task.cancel()`，再用 `_spawn_background_task(self._cancel_agent_session(state), name=f"cron-ghost-cancel-{state.job_id}")` 发起远端取消并移除 `_runs` 记录；无 task 或 task 已结束时只清运行态，不补发取消，也不逐个 await 远端请求。仍保留上游 `_stopping` 拒收关闭协程与 `_drain_background_tasks` 停机排空语义。
- `reload` 编排与单任务排期分离：严格/非严格读取与日志、`self._jobs` 全局快照、`_resolve_local_job_ids`、调用 `_retain_events` 与 `_cancel_ghost_runs` 后第二次取 `now`、单次调用 `_use_db_schedule()` 及全局裁剪 `_crash_recovery_skipped_runs` 均留在 `reload`；循环内只做本机归属与目标支持度筛选（保留原日志），再逐个 `await _plan_job`。循环末尾 `_sync_store_revision()` 与 `_reload_event.set()` 不变。
- 循环控制流等价转换：`_plan_job` 内的原循环 `continue` 全部改为 `return`（含 `next_run_from_db` 返回空 `push_dt` 的防御性直接结束分支），保证空计划不写 expired、不改 enabled、不新增事件；共享的第二次 `now` 同时用于 `_compute_next_run(now_ts=now)`、`wake_already_passed` 和 `in_boot_grace`，不新增 `_now_fn()` 读取。过滤非本机与不支持目标用的 `continue` 保留在 `reload` 循环中。

## 实现形状与验证

`reload` 与拆出的 `_retain_events`（同步）、`_cancel_ghost_runs`（同步）、`_plan_job`（异步）及 `planning.py` 两个纯函数定义跨度均控制在 100 行上下（`_plan_job` 内历史长注释已收敛为三条核心规则说明），便于独立阅读与回退。

验证结果（同一项目 `.venv`，Python 3.11，锁文件 `uv.lock` 与上游一致）：

- 基线先行断言：实现前先在未修改的基线代码上补入并跑通 4 个原行为测试，覆盖 DB 缺失补算写回成功/失败（仅成功写回更新内存字段，两种都排入相差提前量的 wake/push，不递归 reload 且每轮只读一次 DB 标志）及已有时间跳过 `ensure`；`ensure` 返回空时的防御空计划（保留到点事件、不新增事件、不写过期、不改 enabled）；混合队列连续两次 reload 后 wake 索引键集合、保留前后原对象 `is` 身份与 seq 不变（预置 `_seq=13` 并断言新入堆事件 seq 均大于 13，锁定 `_seq` 不重置不变量）；ghost 远端取消阻塞时 reload 不等待且后台任务受管并在完成后自动移出集合。另补 1 个多任务共享第二次排期取时、单次 DB 模式读取与迁走任务启动抑制保留测试（只断言两次队列取时点分离与共享值，不限制全方法时钟总次数）和 1 个纯函数契约测试。
- 分组回归（返回码均 0）：D 237 passed（基线 D 为 231，净增 6 个新增用例全部通过）、E 20 passed、F 1 passed、Cleanup（账户撤销定时清理）39 passed、Trace（`test_cron_traces_only_the_executed_chat`）3 passed；A 115 passed、B 219 passed、G 106 passed、core 735 passed（相对基线净增 6 个新增节点，未减少既有覆盖）。基线与候选同范围干净归档对照结果另存本地交接证据。
- basedpyright（统一指定 `.venv/bin/python`，按消息指纹比对）：`scheduler.py` 基线 63 errors（61 条行内 + 2 条文件级循环导入提示），改造后与新增 `planning.py` 合并扫描同为 63 errors，新增错误指纹 0，`planning.py` 自身 0 诊断。临时安装的类型检查依赖未写入 `pyproject.toml`/`uv.lock`。
- import 顺序检查变更文件违规 0；公开签名、`_schedule_event`、`_enqueue_event`、`_drop_run_events`、`_use_db_schedule` 与认领/推送入口名称均保留。

## 2026-12-29 验证修订

幽灵任务取消测试在 `reload()` 返回时核对本地清理和后台登记，另用事件观察远端取消启动，再放行并验证自动移除。
只修正测试对事件循环调度顺序的假设，不改变上述托管决策。Python 3.14 回归与负向对照见
[故障记录](../bugfix/cron/B_20261229_2300_cron-reload-cancel-sync.md)。
