---
title: 实施与决策 F索引
author: sync_documents.py
generated: true
---

# 实施与决策 F索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [application](#module-application) |
| [channel_manager](#module-channel_manager) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/web](#module-channel_manager-web) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/runtime_management_extension](#module-extensions-runtime_management_extension) |
| [routing](#module-routing) |
| [southbound/orchestration](#module-southbound-orchestration) |

<a id="module-application"></a>

## application

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_1020_remove_message_forward_wrapper](F_20261208_1020_remove_message_forward_wrapper.md) | F | 移除冗余消息转发包装器 | Yoggaboomin | 无独立 D：本次仅移除生产路径未使用的私有包装器，无行为或契约变化。 |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261217_1211_gateway_web_outbound_flow_control](F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1141_ag_ui_default_access](F_20261207_1141_ag_ui_default_access.md) | F | AG-UI 默认启用与开放跨域访问 | Yukuan Jia | 无独立 D：本次是现有 AG-UI 入口默认行为的小范围修正，没有独立设计文档。 |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261205_1754_enterprise_user_plane_auth](F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [F_20261217_1211_gateway_web_outbound_flow_control](F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |

<a id="module-enterprise"></a>

## enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |

<a id="module-extensions-agentos"></a>

## extensions/agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |

<a id="module-extensions-runtime_management_extension"></a>

## extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |

<a id="module-routing"></a>

## routing

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261217_1211_gateway_web_outbound_flow_control](F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |

<a id="module-southbound-orchestration"></a>

## southbound/orchestration

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1705_agentos-instance-admission](F_20261204_1705_agentos-instance-admission.md) | F | AgentOS 单节点实例生命周期准入 | ruiqiang2 | [D-20261204-1625-agentos-instance-admission](../designs/active/D-20261204-1625-agentos-instance-admission/design.md) |
