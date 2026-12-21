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
| [channel_manager/im_platforms](#module-channel_manager-im_platforms) |
| [channel_manager/im_platforms/welink](#module-channel_manager-im_platforms-welink) |
| [channel_manager/protocol/acp](#module-channel_manager-protocol-acp) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/web](#module-channel_manager-web) |
| [common](#module-common) |
| [config](#module-config) |
| [config/channel](#module-config-channel) |
| [config/enterprise/tables](#module-config-enterprise-tables) |
| [config/user_preference](#module-config-user_preference) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [enterprise/config/effective](#module-enterprise-config-effective) |
| [enterprise/config/manager_config/core/quota](#module-enterprise-config-manager_config-core-quota) |
| [enterprise/user_plane_auth](#module-enterprise-user_plane_auth) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/runtime_management_extension](#module-extensions-runtime_management_extension) |
| [extensions_v2](#module-extensions_v2) |
| [message_handler](#module-message_handler) |
| [routing](#module-routing) |
| [runtime/cron](#module-runtime-cron) |
| [scripts/gateway_perf](#module-scripts-gateway_perf) |
| [southbound/control](#module-southbound-control) |
| [southbound/orchestration](#module-southbound-orchestration) |
| [southbound/orchestration/delegated](#module-southbound-orchestration-delegated) |
| [storage](#module-storage) |
| [storage/backends](#module-storage-backends) |
| [storage_assembly](#module-storage_assembly) |
| [transport](#module-transport) |

<a id="module-application"></a>

## application

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261208_1020_remove_message_forward_wrapper](F_20261208_1020_remove_message_forward_wrapper.md) | F | 移除冗余消息转发包装器 | Yoggaboomin | 无独立 D：本次仅移除生产路径未使用的私有包装器，无行为或契约变化。 |
| [F_20261210_1525_unify_inbound_model_auth_preprocessing](F_20261210_1525_unify_inbound_model_auth_preprocessing.md) | F | 收敛入站消息 E2A_MODEL_AUTH_PARAM_KEY 剥离与预处理器成员结构 | mingo007 | 无独立 D：局部重构入站归一化与 MessagePreprocessor 成员结构，保持外部协议与 CredentialAccess 注入契约不变。 |
| [F_20261218_2012_web_plaintext_compat](F_20261218_2012_web_plaintext_compat.md) | F | WebChannel 在同一端口兼容旧客户端 | zhuyutong | 无独立 D：沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。 |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261217_1211_gateway_web_outbound_flow_control](F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |

<a id="module-channel_manager-im_platforms"></a>

## channel_manager/im_platforms

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1534_im-workspace-file-dedup](F_20261219_1534_im-workspace-file-dedup.md) | F | 共享工作区文件候选解析器 | mingo007 | 无独立 D：IM 渠道内部共享文件筛选逻辑，保留各渠道的候选提取规则。 |

<a id="module-channel_manager-im_platforms-welink"></a>

## channel_manager/im_platforms/welink

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1411_welink-mention-lookup](F_20261219_1411_welink-mention-lookup.md) | F | WeLink 历史消息按群、发送者和正文匹配待回复任务 | mingo007 | 无独立 D：单渠道内部查询优化，保持既有消息关联规则及投递协议。 |
| [F_20261219_2017_welink-inbound-media](F_20261219_2017_welink-inbound-media.md) | F | 将 WeLink 入站附件下载与文件校验移出事件循环 | mingo007 | 无独立 D：只调整 WeLink 入站附件的内部 I/O 调度和文件选择，不改 CLI、消息协议或游标提交规则。 |

<a id="module-channel_manager-protocol-acp"></a>

## channel_manager/protocol/acp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261211_1715_gateway_message_normalize_event](F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261207_1141_ag_ui_default_access](F_20261207_1141_ag_ui_default_access.md) | F | AG-UI 默认启用与开放跨域访问 | Yukuan Jia | 无独立 D：本次是现有 AG-UI 入口默认行为的小范围修正，没有独立设计文档。 |
| [F_20261211_1715_gateway_message_normalize_event](F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261205_1754_enterprise_user_plane_auth](F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin_system_plugins.md) | F | Gateway 如何加载内置系统插件和普通系统插件 | lizhiyuan | 无独立 D：沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。 |
| [F_20261217_1211_gateway_web_outbound_flow_control](F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261218_2012_web_plaintext_compat](F_20261218_2012_web_plaintext_compat.md) | F | WebChannel 在同一端口兼容旧客户端 | zhuyutong | 无独立 D：沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。 |

<a id="module-common"></a>

## common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin_system_plugins.md) | F | Gateway 如何加载内置系统插件和普通系统插件 | lizhiyuan | 无独立 D：沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。 |

<a id="module-config"></a>

## config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1202_section-write-snapshot](F_20261218_1202_section-write-snapshot.md) | F | 配置段写入复用同一次读取的正文、主键和版本 | mingo007 | 无独立 D：配置仓储内部读写路径优化，并为无主键 YAML 替换补充存储层快照条件删除；无独立设计。 |

<a id="module-config-channel"></a>

## config/channel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1131_channel-config-retries](F_20261218_1131_channel-config-retries.md) | F | 渠道配置写入共用版本冲突重试流程 | mingo007 | 无独立 D：单模块重构，保持渠道配置接口、存储格式和版本冲突规则。 |

<a id="module-config-enterprise-tables"></a>

## config/enterprise/tables

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-config-user_preference"></a>

## config/user_preference

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1401_preference-insert-on-miss](F_20261219_1401_preference-insert-on-miss.md) | F | 复用用户语言偏好首次查询结果 | mingo007 | 无独立 D：单模块内部优化，沿用现有语言解析顺序、存储格式和唯一索引。 |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261219_1709_cron-replay-expiry](F_20261219_1709_cron-replay-expiry.md) | F | 定时任务直播按到期顺序回收空闲回放 | mingo007 | 无独立 D：仅调整进程内回放缓存的过期索引，订阅、TTL 与 Redis 契约不变。 |

<a id="module-enterprise"></a>

## enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |

<a id="module-enterprise-config-effective"></a>

## enterprise/config/effective

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1121_effective-config-ttl](F_20261218_1121_effective-config-ttl.md) | F | 企业生效配置缓存按写入时间回收过期项 | mingo007 | 无独立 D：单模块内部重构，沿用已有 TTL、并发查询与失效语义。 |

<a id="module-enterprise-config-manager_config-core-quota"></a>

## enterprise/config/manager_config/core/quota

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1703_workspace-quota-topk](F_20261219_1703_workspace-quota-topk.md) | F | 工作区用量按页保留排名后再匹配配额策略 | mingo007 | 无独立 D：仅调整查询内部计算顺序，接口与用量存储契约不变。 |

<a id="module-enterprise-user_plane_auth"></a>

## enterprise/user_plane_auth

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-extensions-agentos"></a>

## extensions/agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261210_1341_agentos_auth_revocation_subscription](F_20261210_1341_agentos_auth_revocation_subscription.md) | F | AgentOS 账户吊销订阅实施与决策归档 | yechenzhen | [D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |

<a id="module-extensions-runtime_management_extension"></a>

## extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-extensions_v2"></a>

## extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261211_1715_gateway_message_normalize_event](F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261215_2310_builtin_system_plugins](F_20261215_2310_builtin_system_plugins.md) | F | Gateway 如何加载内置系统插件和普通系统插件 | lizhiyuan | 无独立 D：沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。 |

<a id="module-message_handler"></a>

## message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261211_1715_gateway_message_normalize_event](F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-routing"></a>

## routing

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_0931_agentos_workspace_affinity](F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261217_1211_gateway_web_outbound_flow_control](F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261218_1510_session-subscription-index](F_20261218_1510_session-subscription-index.md) | F | 共享会话按订阅编号和连接定位注销目标 | mingo007 | 无独立 D：仅调整进程内订阅表的查找与清理方式，沿用现有注册、退出和投递契约。 |
| [F_20261219_1952_ws-routing-membership](F_20261219_1952_ws-routing-membership.md) | F | 按 WebSocket 连接索引逻辑路由 | mingo007 | 无独立 D：只调整共享通道的逻辑路由索引，不改物理寻址、出站队列或协议。 |

<a id="module-runtime-cron"></a>

## runtime/cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1738_cron-etcd-migration-delta](F_20261219_1738_cron-etcd-migration-delta.md) | F | 定时任务只回写需要迁移且版本未变的 etcd 记录 | mingo007 | 无独立 D：沿用现有模式推断和版本条件写接口，不改变任务格式或公开契约。 |

<a id="module-scripts-gateway_perf"></a>

## scripts/gateway_perf

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261210_1117_gateway_forwarding_perf](F_20261210_1117_gateway_forwarding_perf.md) | F | Gateway 转发压测工具实施记录 | Yoggaboomin | [D-20261210-0927-gateway-forwarding-perf](../designs/active/D-20261210-0927-gateway-forwarding-perf/design.md) |

<a id="module-southbound-control"></a>

## southbound/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-southbound-orchestration"></a>

## southbound/orchestration

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261204_1705_agentos-instance-admission](F_20261204_1705_agentos-instance-admission.md) | F | AgentOS 单节点实例生命周期准入 | ruiqiang2 | [D-20261204-1625-agentos-instance-admission](../designs/active/D-20261204-1625-agentos-instance-admission/design.md) |

<a id="module-southbound-orchestration-delegated"></a>

## southbound/orchestration/delegated

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-storage"></a>

## storage

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1202_section-write-snapshot](F_20261218_1202_section-write-snapshot.md) | F | 配置段写入复用同一次读取的正文、主键和版本 | mingo007 | 无独立 D：配置仓储内部读写路径优化，并为无主键 YAML 替换补充存储层快照条件删除；无独立设计。 |

<a id="module-storage-backends"></a>

## storage/backends

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1726_yaml-write-snapshot](F_20261219_1726_yaml-write-snapshot.md) | F | 文件后端在单次写锁内复用 YAML 文档 | mingo007 | 无独立 D：仅调整文件后端持锁读写的内部数据传递，不改存储协议和文件格式。 |

<a id="module-storage_assembly"></a>

## storage_assembly

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1455_ag-ui-shared-thread-store](F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-transport"></a>

## transport

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_2012_web_plaintext_compat](F_20261218_2012_web_plaintext_compat.md) | F | WebChannel 在同一端口兼容旧客户端 | zhuyutong | 无独立 D：沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。 |
