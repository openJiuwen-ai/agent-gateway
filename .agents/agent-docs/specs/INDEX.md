---
title: 当前规约 S索引
author: sync_documents.py
generated: true
---

# 当前规约 S索引

由 sync_documents.py 从文档 frontmatter 自动生成；请修改源文档后重新生成，不手工维护。

按模块分组；跨模块文档在各相关分组展示。

## 模块导航

| 模块 |
|---|
| [agentos](#module-agentos) |
| [application](#module-application) |
| [channel_manager](#module-channel_manager) |
| [channel_manager/im_platforms/dingtalk](#module-channel_manager-im_platforms-dingtalk) |
| [channel_manager/im_platforms/feishu](#module-channel_manager-im_platforms-feishu) |
| [channel_manager/im_platforms/wecom](#module-channel_manager-im_platforms-wecom) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/web](#module-channel_manager-web) |
| [common](#module-common) |
| [config_poll](#module-config_poll) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [enterprise/config/manager_config/routers](#module-enterprise-config-manager_config-routers) |
| [enterprise/db](#module-enterprise-db) |
| [extensions/adx](#module-extensions-adx) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/redis](#module-extensions-redis) |
| [extensions/runtime_management_extension](#module-extensions-runtime_management_extension) |
| [extensions_v2/handler_ops](#module-extensions_v2-handler_ops) |
| [message_handler](#module-message_handler) |
| [runtime/cron](#module-runtime-cron) |
| [southbound/data](#module-southbound-data) |
| [southbound/orchestration](#module-southbound-orchestration) |
| [southbound/orchestration/managed](#module-southbound-orchestration-managed) |
| [southbound/orchestration/static](#module-southbound-orchestration-static) |
| [startup](#module-startup) |
| [storage](#module-storage) |
| [storage_assembly](#module-storage_assembly) |

<a id="module-agentos"></a>

## agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_03_web_tls_listeners](agentos/S_03_web_tls_listeners.md) | S | AgentOS Web TLS 监听规约 | gcw_3GcDk5mt | — |

<a id="module-application"></a>

## application

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_application-shutdown](application/S_01_application-shutdown.md) | S | 单进程应用停机规约 | mingo007 | — |
| [S_01_cron-store-capabilities](runtime/S_01_cron-store-capabilities.md) | S | Cron 存储启动迁移判定 | mingo007 | — |
| [S_01_redis-service-lifetime](application/S_01_redis-service-lifetime.md) | S | 服务图 Redis 生命周期规约 | mingo007 | — |
| [S_02_assembly-lifecycle](storage/S_02_assembly-lifecycle.md) | S | 存储装配与释放规约 | mingo007 | — |
| [S_03_persistent-output-io](channel_manager/S_03_persistent-output-io.md) | S | 持久投递本地附件校验规约 | mingo007 | — |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_processing-status-dedup](message_handler/S_01_processing-status-dedup.md) | S | 出站状态帧去重规约 | liangfuqi | — |
| [S_02_channel-config-rollback](channel_manager/S_02_channel-config-rollback.md) | S | 渠道内存配置写入与回滚规约 | mingo007 | — |
| [S_03_persistent-output-io](channel_manager/S_03_persistent-output-io.md) | S | 持久投递本地附件校验规约 | mingo007 | — |
| [S_03_web_tls_listeners](agentos/S_03_web_tls_listeners.md) | S | AgentOS Web TLS 监听规约 | gcw_3GcDk5mt | — |

<a id="module-channel_manager-im_platforms-dingtalk"></a>

## channel_manager/im_platforms/dingtalk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_04_dingtalk-upload-io](channel_manager/S_04_dingtalk-upload-io.md) | S | 钉钉上传文件准备规约 | mingo007 | — |
| [S_05_dingtalk-callback-retirement](channel_manager/S_05_dingtalk-callback-retirement.md) | S | 钉钉 SDK 回调准入与停机规约 | mingo007 | — |

<a id="module-channel_manager-im_platforms-feishu"></a>

## channel_manager/im_platforms/feishu

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_07_feishu-upload-receipt](channel_manager/S_07_feishu-upload-receipt.md) | S | 飞书异步附件上传回执规约 | mingo007 | — |

<a id="module-channel_manager-im_platforms-wecom"></a>

## channel_manager/im_platforms/wecom

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_wecom-ack-lifecycle](channel_manager/S_01_wecom-ack-lifecycle.md) | S | WeCom 数字分身回执生命周期规约 | mingo007 | — |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_http_ingress](ag_ui/S_01_http_ingress.md) | S | AG-UI HTTP 入口规约 | Yukuan Jia | — |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_user_plane_auth](enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |
| [S_02_user_plane_expert_http](enterprise/S_02_user_plane_expert_http.md) | S | 企业版用户面专家包 HTTP 路径规约 | whds5279 | — |

<a id="module-common"></a>

## common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_harmonyos-compatibility](common/S_01_harmonyos-compatibility.md) | S | Gateway 鸿蒙沙箱启动兼容性规约 | zhuyutong | — |
| [S_01_processing-status-dedup](message_handler/S_01_processing-status-dedup.md) | S | 出站状态帧去重规约 | liangfuqi | — |
| [S_02_user_plane_expert_http](enterprise/S_02_user_plane_expert_http.md) | S | 企业版用户面专家包 HTTP 路径规约 | whds5279 | — |

<a id="module-config_poll"></a>

## config_poll

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_assembly-lifecycle](storage/S_02_assembly-lifecycle.md) | S | 存储装配与释放规约 | mingo007 | — |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_cron-store-capabilities](runtime/S_01_cron-store-capabilities.md) | S | Cron 存储启动迁移判定 | mingo007 | — |
| [S_01_workspace_placement](agentos/S_01_workspace_placement.md) | S | 一体机 workspace 归属规约 | Yoggaboomin | — |

<a id="module-enterprise"></a>

## enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_user_plane_auth](enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |
| [S_02_user_plane_expert_http](enterprise/S_02_user_plane_expert_http.md) | S | 企业版用户面专家包 HTTP 路径规约 | whds5279 | — |

<a id="module-enterprise-config-manager_config-routers"></a>

## enterprise/config/manager_config/routers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_runtime-config-notify](enterprise/S_02_runtime-config-notify.md) | S | 企业运行时配置刷新通知规约 | mingo007 | — |

<a id="module-enterprise-db"></a>

## enterprise/db

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_assembly-lifecycle](storage/S_02_assembly-lifecycle.md) | S | 存储装配与释放规约 | mingo007 | — |

<a id="module-extensions-adx"></a>

## extensions/adx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_adx-managed-client](southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |

<a id="module-extensions-agentos"></a>

## extensions/agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_workspace_placement](agentos/S_01_workspace_placement.md) | S | 一体机 workspace 归属规约 | Yoggaboomin | — |
| [S_02_adx-managed-client](southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |
| [S_02_auth_revocation_subscription](agentos/S_02_auth_revocation_subscription.md) | S | AgentOS 账户吊销订阅规约 | yechenzhen | — |

<a id="module-extensions-redis"></a>

## extensions/redis

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_redis-service-lifetime](application/S_01_redis-service-lifetime.md) | S | 服务图 Redis 生命周期规约 | mingo007 | — |

<a id="module-extensions-runtime_management_extension"></a>

## extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_user_plane_auth](enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |

<a id="module-extensions_v2-handler_ops"></a>

## extensions_v2/handler_ops

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_adx-managed-client](southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |

<a id="module-message_handler"></a>

## message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_processing-status-dedup](message_handler/S_01_processing-status-dedup.md) | S | 出站状态帧去重规约 | liangfuqi | — |

<a id="module-runtime-cron"></a>

## runtime/cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_cron-store-capabilities](runtime/S_01_cron-store-capabilities.md) | S | Cron 存储启动迁移判定 | mingo007 | — |

<a id="module-southbound-data"></a>

## southbound/data

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_adx-managed-client](southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |
| [S_04_websocket-connection](southbound/S_04_websocket-connection.md) | S | 南向 WebSocket 连接规约 | mingo007 | — |

<a id="module-southbound-orchestration"></a>

## southbound/orchestration

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_agentos-instance-admission](southbound/S_01_agentos-instance-admission.md) | S | AgentOS 实例创建准入规约 | ruiqiang2 | — |
| [S_02_adx-managed-client](southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |
| [S_03_static-client](southbound/S_03_static-client.md) | S | 固定目标 WebSocket 客户端规约 | zhuyutong | — |

<a id="module-southbound-orchestration-managed"></a>

## southbound/orchestration/managed

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_adx-managed-client](southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |

<a id="module-southbound-orchestration-static"></a>

## southbound/orchestration/static

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_03_static-client](southbound/S_03_static-client.md) | S | 固定目标 WebSocket 客户端规约 | zhuyutong | — |

<a id="module-startup"></a>

## startup

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_harmonyos-compatibility](common/S_01_harmonyos-compatibility.md) | S | Gateway 鸿蒙沙箱启动兼容性规约 | zhuyutong | — |

<a id="module-storage"></a>

## storage

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_01_async-bridge](storage/S_01_async-bridge.md) | S | 同步存储调用桥接规约 | mingo007 | — |
| [S_02_assembly-lifecycle](storage/S_02_assembly-lifecycle.md) | S | 存储装配与释放规约 | mingo007 | — |

<a id="module-storage_assembly"></a>

## storage_assembly

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_assembly-lifecycle](storage/S_02_assembly-lifecycle.md) | S | 存储装配与释放规约 | mingo007 | — |
