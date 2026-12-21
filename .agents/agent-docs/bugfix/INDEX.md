---
title: 故障修复 B索引
author: sync_documents.py
generated: true
---

# 故障修复 B索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [auth](#module-auth) |
| [channel_manager](#module-channel_manager) |
| [channel_manager/im_platforms/wechat](#module-channel_manager-im_platforms-wechat) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/web](#module-channel_manager-web) |
| [common](#module-common) |
| [cron](#module-cron) |
| [extensions_v2](#module-extensions_v2) |
| [message_handler](#module-message_handler) |

<a id="module-auth"></a>

## auth

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1600_login-models-block-model-list](auth/B_20261218_1600_login-models-block-model-list.md) | B | 登录服务卡住时 models.list 整体超时 | zhangfuzhi | 无独立 D：无独立 D，方案由用户确认后直接实施；消费方改动见 jiuwenswarm 仓 B_20261218_1600_login-models-block-model-list。 |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261217_0823_duplicate-processing-status](message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261221_1700_web-unversioned-terminal](message_handler/B_20261221_1700_web-unversioned-terminal.md) | B | Web 轮次通知抢先到达导致会话结束状态被丢弃 | zhongxiaotian | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |

<a id="module-channel_manager-im_platforms-wechat"></a>

## channel_manager/im_platforms/wechat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_2050_keepalive_before_acceptance](ag_ui/B_20261207_2050_keepalive_before_acceptance.md) | B | AG-UI 受理确认前心跳被误判为业务事件 | Yukuan Jia | 无独立 D：单模块协议流过滤缺陷修复，不改变 AG-UI 公共请求或事件契约。 |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1401_standalone-enable-result](extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |
| [B_20261203_0953_execution-completion-marker](message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [B_20261207_1444_team-pause-stream-scope](message_handler/B_20261207_1444_team-pause-stream-scope.md) | B | 团队暂停被拒或回包迟到时误撤接收流 | Yoggaboomin | 无独立 D：按任务中已确认的修复方案落实，沿用现有暂停事件与协议。 |
| [B_20261208_0918_welink-bindings-edition-check-at-import](channel_manager/web/B_20261208_0918_welink-bindings-edition-check-at-import.md) | B | WeLink 本地接口在并行单测中偶发被判为企业版而拒绝 | yechenzhen | 无独立 D：单模块的测试隔离缺陷修复，WeLink 本地接口的企业版判定规则没有变化，无独立设计。 |

<a id="module-common"></a>

## common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261215_1553_parallel-swarmflow-round](cron/B_20261215_1553_parallel-swarmflow-round.md) | B | 同一轮并行运行的 SwarmFlow 工作流提前结束会话 | Yoggaboomin | 无独立 D：在已有轮次完成判定中区分并行工作流，沿用现有事件协议。 |
| [B_20261217_0823_duplicate-processing-status](message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1115_etcd_watch_reload_retry](cron/B_20261204_1115_etcd_watch_reload_retry.md) | B | 恢复 etcd 定时任务监听的重载重试 | Yoggaboomin | 无独立 D：恢复此前的监听重试行为，沿用 etcd 存储已有的退避机制。 |
| [B_20261204_1517_workspace_result_push_retry](cron/B_20261204_1517_workspace_result_push_retry.md) | B | workspace 归属查询失败后重试推送定时任务结果 | Yoggaboomin | 无独立 D：修复既有 workspace 归属过滤中的漏推，沿用当前调度队列，无独立设计。 |
| [B_20261215_1553_parallel-swarmflow-round](cron/B_20261215_1553_parallel-swarmflow-round.md) | B | 同一轮并行运行的 SwarmFlow 工作流提前结束会话 | Yoggaboomin | 无独立 D：在已有轮次完成判定中区分并行工作流，沿用现有事件协议。 |

<a id="module-extensions_v2"></a>

## extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1401_standalone-enable-result](extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |

<a id="module-message_handler"></a>

## message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [B_20261207_1444_team-pause-stream-scope](message_handler/B_20261207_1444_team-pause-stream-scope.md) | B | 团队暂停被拒或回包迟到时误撤接收流 | Yoggaboomin | 无独立 D：按任务中已确认的修复方案落实，沿用现有暂停事件与协议。 |
| [B_20261217_0823_duplicate-processing-status](message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261220_1152_persistent-round-terminal](message_handler/B_20261220_1152_persistent-round-terminal.md) | B | 持久团队流第二轮结束状态被上一轮去重记录拦截 | wangxiaolong100 | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261221_1700_web-unversioned-terminal](message_handler/B_20261221_1700_web-unversioned-terminal.md) | B | Web 轮次通知抢先到达导致会话结束状态被丢弃 | zhongxiaotian | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
