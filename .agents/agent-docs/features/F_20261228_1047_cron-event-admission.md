---
id: F_20261228_1047_cron-event-admission
title: Cron 事件公共准入与归属重试收敛实施记录
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 按已确认的调度器事件准入收敛方案实施，未在仓内另建独立设计提案。
---

# Cron 事件公共准入与归属重试收敛实施记录

## 关联依据与范围

- 基线：排期与重载拆分合入后的上游提交 `c0f9681529b0086798861ce60318c172ec16e00a`。相对原二期起点基线，`scheduler.py` 的 `_handle_event` 代码及行区间未变，`uv.lock` 内容未变；上游仅在 cron 存储与调度测试中新增了部分既有用例，故本次以当前上游基线的实测分组结果作为对照。
- 本次只做事件公共准入提取：新增 `CronSchedulerService._event_admitted(job, state, ev) -> bool`，承接原 `_handle_event` 中归属核对、归属未知时的补发重排、投递目标支持与项目准入检查。`_handle_event` 保留任务缓存取值与回源建缓存、当前运行态读取，准入返回 `False` 时立即返回且不重试。
- 未改边界：不重建运行态、不认领、不改 SQL 与 `_push_allowed` 门禁、不改主动推荐与普通事件的存在性复查/路由重建/启用判断顺序，也不合并两个既有续排触发点；包级导出、`_CLAIM_PUSH_GRACE_SECONDS` 类属性及读取点保持不变。

## 实现决策与交接边界

- 归属与重试口径：补发优先使用传入 `state` 的 `exec_user_id`，缺失回退 `job` owner；归属查询返回未知时重新读取 `self._runs.get(ev.run_id)` 的当前对象，仅对仍有 `result_text` 且未 `pushed_final` 的补发按 UTC 当前时刻加刷新间隔重排一次，随后返回 `False`。明确非本机、目标不支持或项目不允许同样返回 `False` 且不创建运行态。
- 分派与运行态边界保持原位置：主动推荐 wake 仍在普通 store 存在性复查之前分流，并按当时 `self._runs` 重新读取 `manually_triggered`；普通 wake/push 的启用判断沿用首次内存对象；补发在内存缺 `job` 时仍按原逻辑用运行态重建路由且不重复检查目标与项目。上述段落连同两个续排点（主动推荐 wake 收尾段与 push 门禁通过收尾段）留待下一阶段继续收敛并统一续排入口，本期允许 `_handle_event` 暂时超过 150 行。

## 验证结果

- 先补测试后改实现：新增 3 个行为测试先在未修改的基线上运行通过，不引用新函数；覆盖归属查询暂停期间替换新运行态为已发终态（重排 0 次）、仍待发（重排 1 次且间隔/ID 不变）、明确非本机（重排 0 次）且三者均不再查 store、不认领不推送；普通 wake 首次回源启用/二次读停用仍以首次对象认领、二次读不存在触发一次 reload 并退出；补发首次读空、二次存在时按运行态重建路由、不重复查项目、缺状态不新建运行态且仍经过推送门禁。
- 分组回归（返回码均 0，无失败）：基线 D 237、E 20、F 1、Trace 3、core 746；改造后 D 240（净增 3 个新用例）、E 20、F 1、Trace 3、core 749（净增 3），其余数量与基线一致。Trace 覆盖 `test_cron_traces_only_the_executed_chat`。
- 长度与静态检查：`_event_admitted` 定义跨度 42 行（有效行 42），`_handle_event` 跨度 268 行（按阶段约定留待续排收敛阶段压至 150 行内）；basedpyright error 级检查 `scheduler.py` 为 63 errors（与准入提取前基线计数一致，改动行区间 0 诊断）；import 顺序检查违规 0。临时检查工具未写入 `pyproject.toml`/`uv.lock`。
- 未执行项：真实个人版、企业双网关、AgentOS 双节点集群部署验收属于发布前独立环节，本次未执行。
