---
id: F_20261225_1618_cron-controller-input-preparation
title: Cron 控制器创建与更新输入准备拆分实施记录
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules: [agent_gateway/cron]
files:
  - agent_gateway/cron/controller.py
  - tests/unit_tests/gateway/test_cron_controller_commit_baseline.py
designs: []
design_note: 按已确认的定时任务控制器输入准备与写后出口拆分方案实施，未在仓内另建独立设计提案。
---

# Cron 控制器创建与更新输入准备拆分实施记录

## 关联依据与范围

- 基线：上游提交 `0bcd94775507df5c0825426941151c55784bf0ed`（已包含目录分层与统一存储工厂结果）。
- 范围仅限 `CronController` 的创建与更新方法：分离输入准备与存储写入，收敛公共写后重载与导出出口。删除、项目隐藏、toggle 的既有独立流程以及 Scheduler 排期/重载内部实现均不在本次范围内，未改动公开签名、持久化键或依赖 pin。

## 决策归属与取舍

本记录承接目录分层实施记录（`F_20261224_1721_cron-layered-store-factory.md`）未覆盖的控制器内部重构，不改变此前确认的配额、模型解析与目录导出结论。

- 锁边界不变：`create_job` 与 `update_job` 仍由 `_serialize_mutation` 装饰，输入准备、store 写入和重载全部位于同一把 `mutation_lock` 内；内部准备方法不再叠加装饰器，避免锁重入问题。
- 共用写后出口 `_reload_and_export`：两个入口在 store 写入成功后都先 `await self._scheduler.reload()` 再 `return job.to_dict()`。不重读任务、不捕获异常，保持写失败零重载、重载失败只写一次且原异常上抛；重载失败不做补偿回滚，store 已提交内容保留，后续 reload 重读后自愈。
- 创建输入键集合固定：`_prepare_create` 返回传给 `store.create_job(**values)` 的 23 个显式关键字值字典，不对外部 `params` 做无过滤展开；`internal_proactive_sync` 只走独立关键字参数，`_auth_session` 与 `_agentos_project_binding_verified` 提取后剥离，均不落库。
- 更新按键存在性传递：`_prepare_update` 返回传给 `store.update_job` 前的完整 patch，包含派生字段与 `_model_selection_remote_validated` 内部验证标志；不与 existing 做差集、不过滤同值或 `None`、不补齐旧字段。保留 sticky 身份、`service_id`、`agent_id` 与外部下划线键剥离，未知普通键继续交由 store 侧 mutation 忽略。

## 实际实现

- `create_job` 缩减为 `_prepare_create` → `store.create_job(**values)` → `_reload_and_export(job)`；`update_job` 缩减为 `_prepare_update` → `store.update_job(job_id, changes)` → `_reload_and_export(job)`。
- `_prepare_create` 原样保留原创建流程的名称/表达式/启用开关校验、主动推荐内置 id 与 `proactive.tick` 防手动注册保护、企业/个人身份规范化、`mcp`/`targets`/描述/提前唤醒偏移量规范化、默认项目推导与 `project_execution_allowed` 闸门。
- 模型与选择解析拆为小 helper 以满足入口长度约束：`_prepare_create_model` 处理企业模型或远端/本地模型目录解析、`model_selection` 校验和登录模型凭据句柄；`_apply_update_model_patch` 就地处理更新 patch 的模型名重解析、凭据句柄重绑/解绑与远端 `model_selection` 非空校验（显式 `null` 不对 resolver 调用且保留在 patch 中）。两者均为单调用点内的职责内聚提取，原语句相对顺序未变。

## 验证证据

- 在基线与候选同一 `.venv` 下执行分组回归：候选 B 组 219 passed（基线 215 + 本次新增 4 个用例实例）、C 组 61 passed、core 727 passed（基线 723 + 4），返回码均为 0；其中提交基线原有 5 个写后失败与显式 ID 透传断言原样保留通过。
- 新增聚焦用例覆盖：公开入口保留 `_serialize_mutation` 序列化装饰器（不把私有方法名或函数行数固化为单元测试约束）、create/update 共用 `_reload_and_export` 出口、更新 patch 显式 `None` 与未知普通键透传及身份/服务键剥离。
- basedpyright 对 `agent_gateway/cron/controller.py` 按规则与消息文本对照：基线 9 errors，候选 7 errors，新增错误指纹 0；减少的 2 条为原 `create_job` 直传 `group_id`/`bot_id` 时协议签名未声明这两个关键字的历史 `reportCallIssue`，改为类型为 `dict[str, Any]` 的字典展开后不再触发。剩余 7 条历史错误未做无关清理。
- import 顺序检查变更文件违规 0。
