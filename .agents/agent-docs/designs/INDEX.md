---
title: 设计文档索引
author: sync_documents.py
generated: true
---

<!-- 本文件由 .agents/skills/jw-design/scripts/generate_index.py 自动生成，请勿手改。重新生成：python .agents/skills/jw-design/scripts/generate_index.py -->

# 设计文档索引 (INDEX)

按模块目录分组，组内按生命周期展示；跨模块设计在各相关模块下列出。

## 模块目录

| 模块 |
|---|
| [agentos](#module-agentos) |
| [application](#module-application) |
| [channel_manager](#module-channel_manager) |
| [channel_manager/im_platforms/dingtalk](#module-channel_manager-im_platforms-dingtalk) |
| [channel_manager/im_platforms/feishu](#module-channel_manager-im_platforms-feishu) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/web](#module-channel_manager-web) |
| [common](#module-common) |
| [config](#module-config) |
| [config/enterprise/tables](#module-config-enterprise-tables) |
| [config_poll](#module-config_poll) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [enterprise/db](#module-enterprise-db) |
| [enterprise/user_plane_auth](#module-enterprise-user_plane_auth) |
| [extensions](#module-extensions) |
| [extensions/adx](#module-extensions-adx) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/agentos/agentos_router](#module-extensions-agentos-agentos_router) |
| [extensions/redis](#module-extensions-redis) |
| [extensions_v2](#module-extensions_v2) |
| [message_handler](#module-message_handler) |
| [routing](#module-routing) |
| [runtime/cron](#module-runtime-cron) |
| [southbound](#module-southbound) |
| [southbound/data](#module-southbound-data) |
| [southbound/orchestration](#module-southbound-orchestration) |
| [southbound/orchestration/delegated](#module-southbound-orchestration-delegated) |
| [southbound/orchestration/managed](#module-southbound-orchestration-managed) |
| [storage_assembly](#module-storage_assembly) |
| [tests/unit_tests/extensions](#module-tests-unit_tests-extensions) |
| [transport](#module-transport) |

<a id="module-agentos"></a>

## agentos

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261228-1631-agentos-northbound-tls](active/D-20261228-1631-agentos-northbound-tls/design.md) | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | in-development | gcw_3GcDk5mt | security | 2026-12-28 |

<a id="module-application"></a>

## application

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261210-1341-agentos-auth-revocation](active/D-20261210-1341-agentos-auth-revocation/design.md) | AgentOS 账户吊销订阅设计方案 | in-development | yechenzhen | security | 2026-12-22 |
| [D-20261225-1045-managed-router-channel-boundary](active/D-20261225-1045-managed-router-channel-boundary/design.md) | 解除托管路由对北向渠道实现的依赖 | in-development | mingo007 | routing | 2026-12-25 |
| [D-20261225-1152-cron-store-migration-capability](active/D-20261225-1152-cron-store-migration-capability/design.md) | 由 cron 存储声明启动迁移能力 | in-development | mingo007 | scheduler | 2026-12-25 |
| [D-20261228-1631-agentos-northbound-tls](active/D-20261228-1631-agentos-northbound-tls/design.md) | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | in-development | gcw_3GcDk5mt | security | 2026-12-28 |
| [D-20261229-1014-application-shutdown](active/D-20261229-1014-application-shutdown/design.md) | 单进程 Gateway 停机故障隔离设计方案 | in-development | mingo007 | core | 2026-12-29 |
| [D-20261229-2247-redis-service-lifetime](active/D-20261229-2247-redis-service-lifetime/design.md) | 企业服务图的 Redis 生命周期设计方案 | in-development | mingo007 | storage | 2026-12-29 |
| [D-20261230-1346-persistent-output-io](active/D-20261230-1346-persistent-output-io/design.md) | 持久投递本地附件异步校验设计方案 | in-development | mingo007 | channel | 2026-12-30 |

<a id="module-channel_manager"></a>

## channel_manager

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261217-0115-processing-status-dedup](proposals/D-20261217-0115-processing-status-dedup/design.md) | 版本化下行帧的单调去重 | draft | liangfuqi | messaging | 2026-12-17 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](active/D-20261205-1646-enterprise-user-plane-auth/design.md) | 企业版用户面认证与准入收进 Gateway 设计方案 | in-development | yechenzhen | security | 2026-12-09 |
| [D-20261210-0927-gateway-forwarding-perf](active/D-20261210-0927-gateway-forwarding-perf/design.md) | Gateway 转发性能基线设计 | in-development | Yoggaboomin | tooling | 2026-12-10 |
| [D-20261210-1341-agentos-auth-revocation](active/D-20261210-1341-agentos-auth-revocation/design.md) | AgentOS 账户吊销订阅设计方案 | in-development | yechenzhen | security | 2026-12-22 |
| [D-20261225-1045-managed-router-channel-boundary](active/D-20261225-1045-managed-router-channel-boundary/design.md) | 解除托管路由对北向渠道实现的依赖 | in-development | mingo007 | routing | 2026-12-25 |
| [D-20261228-1631-agentos-northbound-tls](active/D-20261228-1631-agentos-northbound-tls/design.md) | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | in-development | gcw_3GcDk5mt | security | 2026-12-28 |
| [D-20261229-1840-channel-config-rollback](active/D-20261229-1840-channel-config-rollback/design.md) | 渠道配置回调失败时按写入范围回滚设计方案 | in-development | mingo007 | channel | 2026-12-29 |
| [D-20261230-1346-persistent-output-io](active/D-20261230-1346-persistent-output-io/design.md) | 持久投递本地附件异步校验设计方案 | in-development | mingo007 | channel | 2026-12-30 |

<a id="module-channel_manager-im_platforms-dingtalk"></a>

## channel_manager/im_platforms/dingtalk

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1357-dingtalk-upload-io](active/D-20261230-1357-dingtalk-upload-io/design.md) | 钉钉上传的本地文件准备与请求调度设计方案 | in-development | mingo007 | channel | 2026-12-30 |
| [D-20261230-1406-dingtalk-callback-retirement](active/D-20261230-1406-dingtalk-callback-retirement/design.md) | 钉钉 SDK 回调停机准入设计方案 | in-development | mingo007 | channel | 2026-12-30 |

<a id="module-channel_manager-im_platforms-feishu"></a>

## channel_manager/im_platforms/feishu

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1139-feishu-card-finalization](active/D-20261230-1139-feishu-card-finalization/design.md) | 飞书流式卡片收尾归属设计方案 | in-development | mingo007 | channel | 2026-12-30 |
| [D-20261230-1442-feishu-upload-receipt](active/D-20261230-1442-feishu-upload-receipt/design.md) | 飞书附件上传回执与文件句柄绑定设计方案 | in-development | mingo007 | channel | 2026-12-30 |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |

<a id="module-channel_manager-web"></a>

## channel_manager/web

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |
| [D-20261229-2304-web-cron-live-response](active/D-20261229-2304-web-cron-live-response/design.md) | Web Cron 直播响应持有订阅设计方案 | in-development | mingo007 | channel | 2026-12-29 |
| [D-20261230-0956-web-registration-lifetime](active/D-20261230-0956-web-registration-lifetime/design.md) | Web 主连接注册与退出配对设计方案 | in-development | mingo007 | channel | 2026-12-30 |

<a id="module-common"></a>

## common

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261217-0115-processing-status-dedup](proposals/D-20261217-0115-processing-status-dedup/design.md) | 版本化下行帧的单调去重 | draft | liangfuqi | messaging | 2026-12-17 |

<a id="module-config"></a>

## config

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-0907-cluster-identity-publication](active/D-20261230-0907-cluster-identity-publication/design.md) | 集群身份异步读取与缓存发布设计方案 | in-development | mingo007 | enterprise | 2026-12-30 |

<a id="module-config-enterprise-tables"></a>

## config/enterprise/tables

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |

<a id="module-config_poll"></a>

## config_poll

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-0907-cluster-identity-publication](active/D-20261230-0907-cluster-identity-publication/design.md) | 集群身份异步读取与缓存发布设计方案 | in-development | mingo007 | enterprise | 2026-12-30 |

<a id="module-cron"></a>

## cron

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261225-1152-cron-store-migration-capability](active/D-20261225-1152-cron-store-migration-capability/design.md) | 由 cron 存储声明启动迁移能力 | in-development | mingo007 | scheduler | 2026-12-25 |

<a id="module-enterprise"></a>

## enterprise

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](active/D-20261205-1646-enterprise-user-plane-auth/design.md) | 企业版用户面认证与准入收进 Gateway 设计方案 | in-development | yechenzhen | security | 2026-12-09 |

<a id="module-enterprise-db"></a>

## enterprise/db

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-2336-team-store-startup-rollback](active/D-20261229-2336-team-store-startup-rollback/design.md) | 团队共享库启动失败时按尝试回收连接线程 | in-development | mingo007 | enterprise | 2026-12-29 |
| [D-20261229-2350-team-store-call-deadline](active/D-20261229-2350-team-store-call-deadline/design.md) | 区分团队共享库的操作超时和跨线程等待超时 | in-development | mingo007 | enterprise | 2026-12-29 |
| [D-20261229-2359-team-store-reconnect-owner](active/D-20261229-2359-team-store-reconnect-owner/design.md) | 团队库按超时操作所属连接合并重连 | in-development | mingo007 | enterprise | 2026-12-30 |

<a id="module-enterprise-user_plane_auth"></a>

## enterprise/user_plane_auth

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |
| [D-20261230-1048-user-plane-gate-close](active/D-20261230-1048-user-plane-gate-close/design.md) | 企业用户面门禁停机时的连接回收设计方案 | in-development | mingo007 | enterprise | 2026-12-30 |

<a id="module-extensions"></a>

## extensions

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](active/D-20261205-1646-enterprise-user-plane-auth/design.md) | 企业版用户面认证与准入收进 Gateway 设计方案 | in-development | yechenzhen | security | 2026-12-09 |

<a id="module-extensions-adx"></a>

## extensions/adx

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261225-1045-managed-router-channel-boundary](active/D-20261225-1045-managed-router-channel-boundary/design.md) | 解除托管路由对北向渠道实现的依赖 | in-development | mingo007 | routing | 2026-12-25 |
| [D-20261230-1247-managed-client-shutdown](active/D-20261230-1247-managed-client-shutdown/design.md) | 托管客户端持有断开与最终关停任务 | in-development | mingo007 | routing | 2026-12-30 |

<a id="module-extensions-agentos"></a>

## extensions/agentos

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261210-1341-agentos-auth-revocation](active/D-20261210-1341-agentos-auth-revocation/design.md) | AgentOS 账户吊销订阅设计方案 | in-development | yechenzhen | security | 2026-12-22 |
| [D-20261229-1429-revocation-round-isolation](active/D-20261229-1429-revocation-round-isolation/design.md) | AgentOS 吊销订阅轮次隔离设计方案 | in-development | mingo007 | extensions | 2026-12-29 |
| [D-20261229-1759-revocation-store-lifecycle](active/D-20261229-1759-revocation-store-lifecycle/design.md) | AgentOS 吊销订阅快照客户端生命周期设计方案 | in-development | mingo007 | extensions | 2026-12-29 |

<a id="module-extensions-agentos-agentos_router"></a>

## extensions/agentos/agentos_router

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1236-agentos-iam-transport-close](active/D-20261230-1236-agentos-iam-transport-close/design.md) | AgentOS 认证器接入托管客户端关停 | in-development | mingo007 | extensions | 2026-12-30 |
| [D-20261230-1247-managed-client-shutdown](active/D-20261230-1247-managed-client-shutdown/design.md) | 托管客户端持有断开与最终关停任务 | in-development | mingo007 | routing | 2026-12-30 |

<a id="module-extensions-redis"></a>

## extensions/redis

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-2247-redis-service-lifetime](active/D-20261229-2247-redis-service-lifetime/design.md) | 企业服务图的 Redis 生命周期设计方案 | in-development | mingo007 | storage | 2026-12-29 |

<a id="module-extensions_v2"></a>

## extensions_v2

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261229-2144-extension-shutdown-drain](active/D-20261229-2144-extension-shutdown-drain/design.md) | 扩展装配停机时完整收回本轮资源 | in-development | mingo007 | extensions | 2026-12-29 |
| [D-20261229-2156-extension-build-lifetime](active/D-20261229-2156-extension-build-lifetime/design.md) | 按构建结果划分扩展内置处理器的清理责任 | in-development | mingo007 | extensions | 2026-12-29 |
| [D-20261229-2223-extension-member-sync-stop](active/D-20261229-2223-extension-member-sync-stop/design.md) | Gateway 成员同步停机顺序设计方案 | in-development | mingo007 | extensions | 2026-12-29 |

<a id="module-message_handler"></a>

## message_handler

### 开发前 (proposals)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261217-0115-processing-status-dedup](proposals/D-20261217-0115-processing-status-dedup/design.md) | 版本化下行帧的单调去重 | draft | liangfuqi | messaging | 2026-12-17 |

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261210-0927-gateway-forwarding-perf](active/D-20261210-0927-gateway-forwarding-perf/design.md) | Gateway 转发性能基线设计 | in-development | Yoggaboomin | tooling | 2026-12-10 |
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |

<a id="module-routing"></a>

## routing

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261210-0927-gateway-forwarding-perf](active/D-20261210-0927-gateway-forwarding-perf/design.md) | Gateway 转发性能基线设计 | in-development | Yoggaboomin | tooling | 2026-12-10 |
| [D-20261210-1341-agentos-auth-revocation](active/D-20261210-1341-agentos-auth-revocation/design.md) | AgentOS 账户吊销订阅设计方案 | in-development | yechenzhen | security | 2026-12-22 |
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |
| [D-20261230-1010-ws-writer-drain-lifetime](active/D-20261230-1010-ws-writer-drain-lifetime/design.md) | WebSocket 写任务与队列成对回收设计方案 | in-development | mingo007 | routing | 2026-12-30 |

<a id="module-runtime-cron"></a>

## runtime/cron

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261225-1152-cron-store-migration-capability](active/D-20261225-1152-cron-store-migration-capability/design.md) | 由 cron 存储声明启动迁移能力 | in-development | mingo007 | scheduler | 2026-12-25 |

<a id="module-southbound"></a>

## southbound

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261210-0927-gateway-forwarding-perf](active/D-20261210-0927-gateway-forwarding-perf/design.md) | Gateway 转发性能基线设计 | in-development | Yoggaboomin | tooling | 2026-12-10 |

<a id="module-southbound-data"></a>

## southbound/data

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1155-southbound-pool-retirement](active/D-20261230-1155-southbound-pool-retirement/design.md) | 南向连接池在等待者取消后继续释放连接的设计方案 | in-development | mingo007 | protocol | 2026-12-30 |
| [D-20261230-1219-runtime-push-drain](active/D-20261230-1219-runtime-push-drain/design.md) | Runtime 关停只等待推送准备和路由收尾 | in-development | mingo007 | routing | 2026-12-30 |
| [D-20261230-1257-managed-ws-retry-guard](active/D-20261230-1257-managed-ws-retry-guard/design.md) | 托管 WebSocket 按建连尝试校验重试资格 | in-development | mingo007 | routing | 2026-12-30 |
| [D-20261230-1308-websocket-handshake-retirement](active/D-20261230-1308-websocket-handshake-retirement/design.md) | 南向 WebSocket 握手沿用原连接代次 | in-development | mingo007 | routing | 2026-12-30 |
| [D-20261230-1323-websocket-failure-owner](active/D-20261230-1323-websocket-failure-owner/design.md) | 南向 WebSocket 收发故障按代次处理设计方案 | in-development | mingo007 | protocol | 2026-12-30 |

<a id="module-southbound-orchestration"></a>

## southbound/orchestration

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261204-1625-agentos-instance-admission](active/D-20261204-1625-agentos-instance-admission/design.md) | AgentOS 单节点实例上限生命周期准入设计方案 | in-development | ruiqiang2 | core | 2026-12-04 |

<a id="module-southbound-orchestration-delegated"></a>

## southbound/orchestration/delegated

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1219-runtime-push-drain](active/D-20261230-1219-runtime-push-drain/design.md) | Runtime 关停只等待推送准备和路由收尾 | in-development | mingo007 | routing | 2026-12-30 |

<a id="module-southbound-orchestration-managed"></a>

## southbound/orchestration/managed

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261225-1045-managed-router-channel-boundary](active/D-20261225-1045-managed-router-channel-boundary/design.md) | 解除托管路由对北向渠道实现的依赖 | in-development | mingo007 | routing | 2026-12-25 |
| [D-20261230-1247-managed-client-shutdown](active/D-20261230-1247-managed-client-shutdown/design.md) | 托管客户端持有断开与最终关停任务 | in-development | mingo007 | routing | 2026-12-30 |
| [D-20261230-1257-managed-ws-retry-guard](active/D-20261230-1257-managed-ws-retry-guard/design.md) | 托管 WebSocket 按建连尝试校验重试资格 | in-development | mingo007 | routing | 2026-12-30 |

<a id="module-storage_assembly"></a>

## storage_assembly

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | in-development | Yukuan Jia | storage | 2026-12-22 |

<a id="module-tests-unit_tests-extensions"></a>

## tests/unit_tests/extensions

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261230-1936-workspace-link-fixtures](active/D-20261230-1936-workspace-link-fixtures/design.md) | 托管工作区目录链接测试设计方案 | in-development | mingo007 | tooling | 2026-12-30 |

<a id="module-transport"></a>

## transport

### 开发中 (active)

| ID | 标题 | 状态 | 作者 | 领域 | 更新日期 |
|---|---|---|---|---|---|
| [D-20261228-1631-agentos-northbound-tls](active/D-20261228-1631-agentos-northbound-tls/design.md) | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | in-development | gcw_3GcDk5mt | security | 2026-12-28 |
