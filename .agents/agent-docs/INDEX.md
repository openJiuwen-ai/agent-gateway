---
title: D/F/B/S 文档总索引
author: sync_documents.py
generated: true
---

# D/F/B/S 文档总索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [channel_manager](#module-channel_manager) |
| [channel_manager/im_platforms/wechat](#module-channel_manager-im_platforms-wechat) |
| [channel_manager/web](#module-channel_manager-web) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [extensions](#module-extensions) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/runtime_management_extension](#module-extensions-runtime_management_extension) |
| [extensions_v2](#module-extensions_v2) |
| [message_handler](#module-message_handler) |
| [未分类](#module-unclassified) |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) | D | 企业版用户面认证与准入收进 Gateway 设计方案 | yechenzhen | — |

<a id="module-channel_manager-im_platforms-wechat"></a>

## channel_manager/im_platforms/wechat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](bugfix/message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](features/F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [B_20261202_1401_standalone-enable-result](bugfix/extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |
| [B_20261203_0953_execution-completion-marker](bugfix/message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [S_01_user_plane_auth](specs/enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](features/F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [B_20261204_1115_etcd_watch_reload_retry](bugfix/cron/B_20261204_1115_etcd_watch_reload_retry.md) | B | 恢复 etcd 定时任务监听的重载重试 | Yoggaboomin | 无独立 D：恢复此前的监听重试行为，沿用 etcd 存储已有的退避机制。 |
| [B_20261204_1517_workspace_result_push_retry](bugfix/cron/B_20261204_1517_workspace_result_push_retry.md) | B | workspace 归属查询失败后重试推送定时任务结果 | Yoggaboomin | 无独立 D：修复既有 workspace 归属过滤中的漏推，沿用当前调度队列，无独立设计。 |
| [S_01_workspace_placement](specs/agentos/S_01_workspace_placement.md) | S | 一体机 workspace 归属规约 | Yoggaboomin | — |

<a id="module-enterprise"></a>

## enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) | D | 企业版用户面认证与准入收进 Gateway 设计方案 | yechenzhen | — |
| [F_20261205_1754_enterprise_user_plane_auth](features/F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [S_01_user_plane_auth](specs/enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |

<a id="module-extensions"></a>

## extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) | D | 企业版用户面认证与准入收进 Gateway 设计方案 | yechenzhen | — |

<a id="module-extensions-agentos"></a>

## extensions/agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](features/F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [S_01_workspace_placement](specs/agentos/S_01_workspace_placement.md) | S | 一体机 workspace 归属规约 | Yoggaboomin | — |

<a id="module-extensions-runtime_management_extension"></a>

## extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](features/F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [S_01_user_plane_auth](specs/enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |

<a id="module-extensions_v2"></a>

## extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1401_standalone-enable-result](bugfix/extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |

<a id="module-message_handler"></a>

## message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](bugfix/message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [README](designs/README.md) | D | 设计资产 | 待确认 | — |
| [REGISTRY](designs/REGISTRY.md) | D | 历史设计编号台账（REGISTRY） | 待确认 | — |
