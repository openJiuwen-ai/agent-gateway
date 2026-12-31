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
| [agentos](#module-agentos) |
| [application](#module-application) |
| [auth](#module-auth) |
| [channel_manager](#module-channel_manager) |
| [channel_manager/im_platforms](#module-channel_manager-im_platforms) |
| [channel_manager/im_platforms/dingtalk](#module-channel_manager-im_platforms-dingtalk) |
| [channel_manager/im_platforms/feishu](#module-channel_manager-im_platforms-feishu) |
| [channel_manager/im_platforms/wechat](#module-channel_manager-im_platforms-wechat) |
| [channel_manager/im_platforms/wecom](#module-channel_manager-im_platforms-wecom) |
| [channel_manager/im_platforms/welink](#module-channel_manager-im_platforms-welink) |
| [channel_manager/im_platforms/xiaoyi](#module-channel_manager-im_platforms-xiaoyi) |
| [channel_manager/protocol/acp](#module-channel_manager-protocol-acp) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/tui](#module-channel_manager-tui) |
| [channel_manager/web](#module-channel_manager-web) |
| [common](#module-common) |
| [config](#module-config) |
| [config/channel](#module-config-channel) |
| [config/enterprise/tables](#module-config-enterprise-tables) |
| [config/permissions](#module-config-permissions) |
| [config/user_preference](#module-config-user_preference) |
| [config_poll](#module-config_poll) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [enterprise/capabilities/experts](#module-enterprise-capabilities-experts) |
| [enterprise/config/effective](#module-enterprise-config-effective) |
| [enterprise/config/manager_config](#module-enterprise-config-manager_config) |
| [enterprise/config/manager_config/core/quota](#module-enterprise-config-manager_config-core-quota) |
| [enterprise/config/manager_config/routers](#module-enterprise-config-manager_config-routers) |
| [enterprise/db](#module-enterprise-db) |
| [enterprise/user_plane_auth](#module-enterprise-user_plane_auth) |
| [extensions](#module-extensions) |
| [extensions/adx](#module-extensions-adx) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/agentos/agentos_router](#module-extensions-agentos-agentos_router) |
| [extensions/redis](#module-extensions-redis) |
| [extensions/runtime_management_extension](#module-extensions-runtime_management_extension) |
| [extensions/sdk](#module-extensions-sdk) |
| [extensions_v2](#module-extensions_v2) |
| [extensions_v2/handler_ops](#module-extensions_v2-handler_ops) |
| [extensions_v2/management](#module-extensions_v2-management) |
| [extensions_v2/webui](#module-extensions_v2-webui) |
| [gateway_lock.py](#module-gateway_lock-py) |
| [health_check](#module-health_check) |
| [heartbeat](#module-heartbeat) |
| [hooks](#module-hooks) |
| [message_handler](#module-message_handler) |
| [resources](#module-resources) |
| [routing](#module-routing) |
| [runtime](#module-runtime) |
| [runtime/cron](#module-runtime-cron) |
| [scripts](#module-scripts) |
| [scripts/gateway_perf](#module-scripts-gateway_perf) |
| [southbound](#module-southbound) |
| [southbound/control](#module-southbound-control) |
| [southbound/data](#module-southbound-data) |
| [southbound/orchestration](#module-southbound-orchestration) |
| [southbound/orchestration/delegated](#module-southbound-orchestration-delegated) |
| [southbound/orchestration/managed](#module-southbound-orchestration-managed) |
| [southbound/orchestration/static](#module-southbound-orchestration-static) |
| [startup](#module-startup) |
| [storage](#module-storage) |
| [storage/backends](#module-storage-backends) |
| [storage/backends/db](#module-storage-backends-db) |
| [storage_assembly](#module-storage_assembly) |
| [telemetry.py](#module-telemetry-py) |
| [tests/unit_tests/extensions](#module-tests-unit_tests-extensions) |
| [tests/unit_tests/gateway](#module-tests-unit_tests-gateway) |
| [transport](#module-transport) |
| [未分类](#module-unclassified) |

<a id="module-agentos"></a>

## agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) | D | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | gcw_3GcDk5mt | — |
| [S_03_web_tls_listeners](specs/agentos/S_03_web_tls_listeners.md) | S | AgentOS Web TLS 监听规约 | gcw_3GcDk5mt | — |

<a id="module-application"></a>

## application

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) | D | AgentOS 账户吊销订阅设计方案 | yechenzhen | — |
| [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) | D | 解除托管路由对北向渠道实现的依赖 | mingo007 | — |
| [D-20261225-1152-cron-store-migration-capability](designs/active/D-20261225-1152-cron-store-migration-capability/design.md) | D | 由 cron 存储声明启动迁移能力 | mingo007 | — |
| [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) | D | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | gcw_3GcDk5mt | — |
| [D-20261229-1014-application-shutdown](designs/active/D-20261229-1014-application-shutdown/design.md) | D | 单进程 Gateway 停机故障隔离设计方案 | mingo007 | — |
| [D-20261229-2247-redis-service-lifetime](designs/active/D-20261229-2247-redis-service-lifetime/design.md) | D | 企业服务图的 Redis 生命周期设计方案 | mingo007 | — |
| [D-20261230-1346-persistent-output-io](designs/active/D-20261230-1346-persistent-output-io/design.md) | D | 持久投递本地附件异步校验设计方案 | mingo007 | — |
| [F_20261208_1020_remove_message_forward_wrapper](features/F_20261208_1020_remove_message_forward_wrapper.md) | F | 移除冗余消息转发包装器 | Yoggaboomin | 无独立 D：本次仅移除生产路径未使用的私有包装器，无行为或契约变化。 |
| [F_20261210_1525_unify_inbound_model_auth_preprocessing](features/F_20261210_1525_unify_inbound_model_auth_preprocessing.md) | F | 收敛入站消息 E2A_MODEL_AUTH_PARAM_KEY 剥离与预处理器成员结构 | mingo007 | 无独立 D：局部重构入站归一化与 MessagePreprocessor 成员结构，保持外部协议与 CredentialAccess 注入契约不变。 |
| [F_20261218_2012_web_plaintext_compat](features/F_20261218_2012_web_plaintext_compat.md) | F | WebChannel 在同一端口兼容旧客户端 | zhuyutong | 无独立 D：沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。 |
| [F_20261221_1052_channel-mount-declarations](features/F_20261221_1052_channel-mount-declarations.md) | F | 统一启动期通道挂载模型 | d-0771 | 无独立 D：方案二（统一启动期通道挂载模型）实施记录；前置方案一（部署 profile 与 StartupContext）已随 MR !1191 合入 upstream/develop。无独立设计文档入库。 |
| [F_20261223_1715_channel-config-dispatch](features/F_20261223_1715_channel-config-dispatch.md) | F | 可选渠道按构建器登记顺序应用配置 | mingo007 | 无独立 D：复用现有私有登记表，不改变配置、生命周期或渠道接口。 |
| [F_20261224_1424_application-prewarm-lifecycle](features/F_20261224_1424_application-prewarm-lifecycle.md) | F | 单进程宿主的渠道预热同步任务归属 | mingo007 | 无独立 D：仅收拢 application 内已有的预热任务和请求构造，保留回调、启停阶段和南向契约。 |
| [F_20261224_1721_cron-layered-store-factory](features/F_20261224_1721_cron-layered-store-factory.md) | F | Cron 目录分层与统一存储工厂实施与决策归档 | d-0771 | 无独立 D：基于已确认的目录分层、工厂收敛与接口兼容方案实施，未在仓内另建独立设计提案。 |
| [F_20261225_1045_managed-router-channel-boundary](features/F_20261225_1045_managed-router-channel-boundary.md) | F | 应用层桥接渠道能力并解除托管路由反向依赖 | mingo007 | [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) |
| [F_20261225_1155_cron-store-migration-capability](features/F_20261225_1155_cron-store-migration-capability.md) | F | Cron 启动迁移改由存储能力驱动 | mingo007 | [D-20261225-1152-cron-store-migration-capability](designs/active/D-20261225-1152-cron-store-migration-capability/design.md) |
| [F_20261228_2033_startup-tcp-probe](features/F_20261228_2033_startup-tcp-probe.md) | F | 将启动时的同步 TCP 探测移出事件循环 | mingo007 | 无独立 D：仅调整 application 内部探测的执行位置，保留首连契约。 |
| [F_20261228_2156_assembly-rollback-cancellation](features/F_20261228_2156_assembly-rollback-cancellation.md) | F | 服务装配回滚隔离清理项的取消 | mingo007 | 无独立 D：补齐应用装配内部已有的逐项回滚语义，不改变公开接口与正常停机顺序。 |
| [F_20261229_0957_assembly-edition-isolation](features/F_20261229_0957_assembly-edition-isolation.md) | F | 统一应用装配测试的版本输入 | mingo007 | 无独立 D：单个参数化测试的输入隔离，沿用真实版本闸门和已有行为断言。 |
| [F_20261229_1035_application-shutdown](features/F_20261229_1035_application-shutdown.md) | F | 单进程 Gateway 停机故障隔离 | mingo007 | [D-20261229-1014-application-shutdown](designs/active/D-20261229-1014-application-shutdown/design.md) |
| [F_20261229_2254_redis-service-lifetime](features/F_20261229_2254_redis-service-lifetime.md) | F | 企业服务图接管 Redis 运行时的回滚与停止 | mingo007 | [D-20261229-2247-redis-service-lifetime](designs/active/D-20261229-2247-redis-service-lifetime/design.md) |
| [F_20261230_1352_persistent-output-io](features/F_20261230_1352_persistent-output-io.md) | F | 将持久投递内置附件校验移出事件循环 | mingo007 | [D-20261230-1346-persistent-output-io](designs/active/D-20261230-1346-persistent-output-io/design.md) |
| [F_20261231_0704_optional-import-join](features/F_20261231_0704_optional-import-join.md) | F | 可选渠道配置等待同一次模块导入结束后再传递取消 | mingo007 | 无独立 D：仅修正 application 内私有导入等待的取消隔离，不改变渠道接口、停机顺序或已发布配置的归属。 |
| [B_20261226_1845_channel-start-state](bugfix/application/B_20261226_1845_channel-start-state.md) | B | 可选渠道启动任务完成时运行记录仍显示运行中，或迟到回调覆盖停止状态 | mingo007 | 无独立 D：修正 application 内自监听渠道启动任务的状态写入时点，沿用现有生命周期状态、停机流程和异常通知。 |
| [B_20261228_1651_agentos_web_tls](bugfix/channel_manager/B_20261228_1651_agentos_web_tls.md) | B | AgentOS Web TLS 仍对外提供明文入口 | gcw_3GcDk5mt | [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) |
| [B_20261228_2033_startup-tcp-probe](bugfix/application/B_20261228_2033_startup-tcp-probe.md) | B | 首连探测占用事件循环使启动取消晚于握手 | mingo007 | 无独立 D：落实已有异步 I/O 规则，不改变首连策略。 |
| [B_20261228_2156_assembly-rollback-cancellation](bugfix/application/B_20261228_2156_assembly-rollback-cancellation.md) | B | 扩展清理被取消截断服务装配回滚 | mingo007 | 无独立 D：恢复已有装配失败清理约束，未变更扩展协议。 |
| [B_20261229_0957_assembly-edition-isolation](bugfix/application/B_20261229_0957_assembly-edition-isolation.md) | B | 应用装配测试把版本替身留在惰性导入的 Cron 工厂 | mingo007 | 无独立 D：只隔离一个测试的进程级输入，不改变版本判定、选库或对外行为。 |
| [B_20261229_1035_application-shutdown](bugfix/application/B_20261229_1035_application-shutdown.md) | B | 停机异常中断后续清理并覆盖原错 | mingo007 | [D-20261229-1014-application-shutdown](designs/active/D-20261229-1014-application-shutdown/design.md) |
| [B_20261229_1833_prewarm-stop-admission](bugfix/application/B_20261229_1833_prewarm-stop-admission.md) | B | 渠道预热停止后仍能登记工作或继续周期同步 | mingo007 | 无独立 D：同一宿主内完善已确认的预热任务归属，沿用开关、启停顺序及南向请求契约。 |
| [B_20261229_2254_redis-service-lifetime](bugfix/application/B_20261229_2254_redis-service-lifetime.md) | B | 企业服务图退出后仍保留 Redis 客户端和健康任务 | mingo007 | [D-20261229-2247-redis-service-lifetime](designs/active/D-20261229-2247-redis-service-lifetime/design.md) |
| [B_20261230_0929_agentos-ssh-default-off](bugfix/application/B_20261230_0929_agentos-ssh-default-off.md) | B | AgentOS 模板开启 SSH，省略开关时端口配置也会触发监听 | gcw_3GcDk5mt | 无独立 D：修正现有 SSH 布尔开关的模板和缺省行为，沿用原有渠道生命周期。 |
| [B_20261230_1352_persistent-output-io](bugfix/channel_manager/B_20261230_1352_persistent-output-io.md) | B | 后台投递任务同步校验文件阻塞同一事件循环 | mingo007 | [D-20261230-1346-persistent-output-io](designs/active/D-20261230-1346-persistent-output-io/design.md) |
| [B_20261231_0704_optional-import-join](bugfix/application/B_20261231_0704_optional-import-join.md) | B | 可选渠道导入期间重复取消会提前放行配置清理 | mingo007 | 无独立 D：恢复私有导入函数等待线程结束的既有约定，不修改配置回滚或停机规约。 |
| [B_20261231_0854_web-start-rollback](bugfix/application/B_20261231_0854_web-start-rollback.md) | B | Web 启动回滚中断后残留注册或丢失启动错误 | mingo007 | [D-20261229-1014-application-shutdown](designs/active/D-20261229-1014-application-shutdown/design.md) |
| [S_01_application-shutdown](specs/application/S_01_application-shutdown.md) | S | 单进程应用停机规约 | mingo007 | — |
| [S_01_cron-store-capabilities](specs/runtime/S_01_cron-store-capabilities.md) | S | Cron 存储启动迁移判定 | mingo007 | — |
| [S_01_redis-service-lifetime](specs/application/S_01_redis-service-lifetime.md) | S | 服务图 Redis 生命周期规约 | mingo007 | — |
| [S_03_persistent-output-io](specs/channel_manager/S_03_persistent-output-io.md) | S | 持久投递本地附件校验规约 | mingo007 | — |

<a id="module-auth"></a>

## auth

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261230_1744_auth-session-file-identity](features/F_20261230_1744_auth-session-file-identity.md) | F | 登录会话按存档文件标识复用缓存 | mingo007 | 无独立 D：修正单个存储类识别已有原子替换的方式，保持跨进程读取契约、存档格式和登录接口不变。 |
| [B_20261218_1600_login-models-block-model-list](bugfix/auth/B_20261218_1600_login-models-block-model-list.md) | B | 登录服务卡住时 models.list 整体超时 | zhangfuzhi | 无独立 D：无独立 D，方案由用户确认后直接实施；消费方改动见 jiuwenswarm 仓 B_20261218_1600_login-models-block-model-list。 |
| [B_20261222_1718_harmonyos-startup](bugfix/startup/B_20261222_1718_harmonyos-startup.md) | B | 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时 | zhuyutong | 无独立 D：修复 #471 的启动故障，沿用原有配置和锁标记格式。 |
| [B_20261230_1744_auth-session-file-identity](bugfix/auth/B_20261230_1744_auth-session-file-identity.md) | B | 同时间戳替换会话存档后读到旧登录态 | mingo007 | 无独立 D：恢复既定的跨进程会话可见性，不改变持久化数据形态或公开调用方式。 |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) | D | 企业版用户面认证与准入收进 Gateway 设计方案 | yechenzhen | — |
| [D-20261210-0927-gateway-forwarding-perf](designs/active/D-20261210-0927-gateway-forwarding-perf/design.md) | D | Gateway 转发性能基线设计 | Yoggaboomin | — |
| [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) | D | AgentOS 账户吊销订阅设计方案 | yechenzhen | — |
| [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) | D | 版本化下行帧的单调去重 | liangfuqi | — |
| [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) | D | 解除托管路由对北向渠道实现的依赖 | mingo007 | — |
| [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) | D | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | gcw_3GcDk5mt | — |
| [D-20261229-1840-channel-config-rollback](designs/active/D-20261229-1840-channel-config-rollback/design.md) | D | 渠道配置回调失败时按写入范围回滚设计方案 | mingo007 | — |
| [D-20261230-1346-persistent-output-io](designs/active/D-20261230-1346-persistent-output-io/design.md) | D | 持久投递本地附件异步校验设计方案 | mingo007 | — |
| [F_20261217_1211_gateway_web_outbound_flow_control](features/F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |
| [F_20261221_1052_channel-mount-declarations](features/F_20261221_1052_channel-mount-declarations.md) | F | 统一启动期通道挂载模型 | d-0771 | 无独立 D：方案二（统一启动期通道挂载模型）实施记录；前置方案一（部署 profile 与 StartupContext）已随 MR !1191 合入 upstream/develop。无独立设计文档入库。 |
| [F_20261222_2005_heartbeat-job-rpc-share](features/F_20261222_2005_heartbeat-job-rpc-share.md) | F | TUI 与 Web 共用 heartbeat.job.* RPC 适配 | mingo007 | 无独立 D：两侧同构处理器去重，不改公开契约、错误码、payload 与异常语义；渠道差异按参数显式保留。 |
| [F_20261222_2034_im-group-progress-share](features/F_20261222_2034_im-group-progress-share.md) | F | 飞书与企微共用群内进度提示状态机 | mingo007 | 无独立 D：两侧同构状态机去重，不改提示文案、发送方式、日志与状态语义；渠道差异按参数显式保留。 |
| [F_20261222_2200_dingtalk-media-message-share](features/F_20261222_2200_dingtalk-media-message-share.md) | F | 钉钉图片/音频/视频消息下载处理共用实现 | mingo007 | 无独立 D：单模块内部同构实现去重，公开方法签名与返回语义不变，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261225_1045_managed-router-channel-boundary](features/F_20261225_1045_managed-router-channel-boundary.md) | F | 应用层桥接渠道能力并解除托管路由反向依赖 | mingo007 | [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) |
| [F_20261225_1226_channel-manager-background-task-ownership](features/F_20261225_1226_channel-manager-background-task-ownership.md) | F | ChannelManager 统一持有并收尾回调任务 | mingo007 | 无独立 D：仅统一 ChannelManager 内既有入站消息和连接事件回调的任务所有权，不改变回调内容或对外协议，无需独立设计。 |
| [F_20261229_1847_channel-config-rollback](features/F_20261229_1847_channel-config-rollback.md) | F | 渠道管理器按写入范围回滚配置 | mingo007 | [D-20261229-1840-channel-config-rollback](designs/active/D-20261229-1840-channel-config-rollback/design.md) |
| [F_20261229_2131_web-proxy-pump-drain](features/F_20261229_2131_web-proxy-pump-drain.md) | F | Web 代理隧道统一回收双向转发任务 | mingo007 | 无独立 D：局部修复既有任务生命周期，不改变握手、协议或吊销规则。 |
| [F_20261230_1343_persistent-output-fixtures](features/F_20261230_1343_persistent-output-fixtures.md) | F | 分离会话附件内容校验和目录重定向测试 | mingo007 | 无独立 D：单个测试文件内隔离夹具和平台依赖，无生产改动。 |
| [F_20261230_1352_persistent-output-io](features/F_20261230_1352_persistent-output-io.md) | F | 将持久投递内置附件校验移出事件循环 | mingo007 | [D-20261230-1346-persistent-output-io](designs/active/D-20261230-1346-persistent-output-io/design.md) |
| [B_20261208_2134_enterprise-models-catalog](bugfix/channel_manager/B_20261208_2134_enterprise-models-catalog.md) | B | 企业版 web models.list 下发幽灵模型条目 | zmingh | 无独立 D：无独立 D，方案取舍浓缩于修复与遗留节；服务端另一半修复见 jiuwenswarm 仓 B_20261208_2127。 |
| [B_20261217_0823_duplicate-processing-status](bugfix/message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261228_1651_agentos_web_tls](bugfix/channel_manager/B_20261228_1651_agentos_web_tls.md) | B | AgentOS Web TLS 仍对外提供明文入口 | gcw_3GcDk5mt | [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) |
| [B_20261229_1847_channel-config-rollback](bugfix/channel_manager/B_20261229_1847_channel-config-rollback.md) | B | 渠道保存失败覆盖并发成功的配置 | mingo007 | [D-20261229-1840-channel-config-rollback](designs/active/D-20261229-1840-channel-config-rollback/design.md) |
| [B_20261229_2131_web-proxy-pump-drain](bugfix/channel_manager/B_20261229_2131_web-proxy-pump-drain.md) | B | Web 代理隧道取消时转发任务仍占用连接 | mingo007 | 无独立 D：修复单个隧道的退出路径，落实已有双向转发终止约定。 |
| [B_20261230_1343_persistent-output-fixtures](bugfix/channel_manager/B_20261230_1343_persistent-output-fixtures.md) | B | 会话附件测试因目录符号链接权限而中断 | mingo007 | 无独立 D：只修正本地文件测试的前置条件，不改变附件投递契约。 |
| [B_20261230_1352_persistent-output-io](bugfix/channel_manager/B_20261230_1352_persistent-output-io.md) | B | 后台投递任务同步校验文件阻塞同一事件循环 | mingo007 | [D-20261230-1346-persistent-output-io](designs/active/D-20261230-1346-persistent-output-io/design.md) |
| [S_01_processing-status-dedup](specs/message_handler/S_01_processing-status-dedup.md) | S | 出站状态帧去重规约 | liangfuqi | — |
| [S_02_channel-config-rollback](specs/channel_manager/S_02_channel-config-rollback.md) | S | 渠道内存配置写入与回滚规约 | mingo007 | — |
| [S_03_persistent-output-io](specs/channel_manager/S_03_persistent-output-io.md) | S | 持久投递本地附件校验规约 | mingo007 | — |
| [S_03_web_tls_listeners](specs/agentos/S_03_web_tls_listeners.md) | S | AgentOS Web TLS 监听规约 | gcw_3GcDk5mt | — |

<a id="module-channel_manager-im_platforms"></a>

## channel_manager/im_platforms

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1534_im-workspace-file-dedup](features/F_20261219_1534_im-workspace-file-dedup.md) | F | 共享工作区文件候选解析器 | mingo007 | 无独立 D：IM 渠道内部共享文件筛选逻辑，保留各渠道的候选提取规则。 |

<a id="module-channel_manager-im_platforms-dingtalk"></a>

## channel_manager/im_platforms/dingtalk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-1357-dingtalk-upload-io](designs/active/D-20261230-1357-dingtalk-upload-io/design.md) | D | 钉钉上传的本地文件准备与请求调度设计方案 | mingo007 | — |
| [D-20261230-1406-dingtalk-callback-retirement](designs/active/D-20261230-1406-dingtalk-callback-retirement/design.md) | D | 钉钉 SDK 回调停机准入设计方案 | mingo007 | — |
| [F_20261225_1328_dingtalk-stop-task-drain](features/F_20261225_1328_dingtalk-stop-task-drain.md) | F | 钉钉停机等待后台任务结束 | mingo007 | 无独立 D：单个 channel 调整既有后台任务集合的停机等待顺序，不改变任务契约或跨模块设计，因此无需独立设计。 |
| [F_20261230_1400_dingtalk-upload-io](features/F_20261230_1400_dingtalk-upload-io.md) | F | 钉钉上传的本地文件准备移出事件循环 | mingo007 | [D-20261230-1357-dingtalk-upload-io](designs/active/D-20261230-1357-dingtalk-upload-io/design.md) |
| [F_20261230_1409_dingtalk-callback-retirement](features/F_20261230_1409_dingtalk-callback-retirement.md) | F | 钉钉注册停用后拒绝迟到的 SDK 回调 | mingo007 | [D-20261230-1406-dingtalk-callback-retirement](designs/active/D-20261230-1406-dingtalk-callback-retirement/design.md) |
| [B_20261219_1541_dingtalk-file-delivery](bugfix/channel_manager/B_20261219_1541_dingtalk-file-delivery.md) | B | 钉钉兜底文件复用原消息的投递上下文 | mingo007 | 无独立 D：在钉钉渠道内部恢复已有的兜底发送流程，沿用原有文件消息协议和上传开关。 |
| [B_20261230_1400_dingtalk-upload-io](bugfix/channel_manager/B_20261230_1400_dingtalk-upload-io.md) | B | 钉钉文件上传阻塞事件循环并在等待 HTTP 时持有媒体文件 | mingo007 | [D-20261230-1357-dingtalk-upload-io](designs/active/D-20261230-1357-dingtalk-upload-io/design.md) |
| [B_20261230_1409_dingtalk-callback-retirement](bugfix/channel_manager/B_20261230_1409_dingtalk-callback-retirement.md) | B | 钉钉任务排空后旧 SDK 处理器仍能发起宿主投递 | mingo007 | [D-20261230-1406-dingtalk-callback-retirement](designs/active/D-20261230-1406-dingtalk-callback-retirement/design.md) |
| [S_04_dingtalk-upload-io](specs/channel_manager/S_04_dingtalk-upload-io.md) | S | 钉钉上传文件准备规约 | mingo007 | — |
| [S_05_dingtalk-callback-retirement](specs/channel_manager/S_05_dingtalk-callback-retirement.md) | S | 钉钉 SDK 回调准入与停机规约 | mingo007 | — |

<a id="module-channel_manager-im_platforms-feishu"></a>

## channel_manager/im_platforms/feishu

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-1139-feishu-card-finalization](designs/active/D-20261230-1139-feishu-card-finalization/design.md) | D | 飞书流式卡片收尾归属设计方案 | mingo007 | — |
| [D-20261230-1442-feishu-upload-receipt](designs/active/D-20261230-1442-feishu-upload-receipt/design.md) | D | 飞书附件上传回执与文件句柄绑定设计方案 | mingo007 | — |
| [F_20261223_1414_feishu-post-decode-once](features/F_20261223_1414_feishu-post-decode-once.md) | F | 飞书富文本正文和内嵌图片复用一次解码与语言选择 | mingo007 | 无独立 D：仅复用飞书单条入站消息的解码结果，不改变协议、下载或落盘策略，无需独立设计。 |
| [F_20261225_1320_feishu-progress-stop-ownership](features/F_20261225_1320_feishu-progress-stop-ownership.md) | F | Feishu 群进度提示停机收尾 | mingo007 | 无独立 D：单个 channel 调用既有共享 tracker 收尾接口，不改变 tracker 契约或跨模块设计，因此无需独立设计。 |
| [F_20261228_2040_feishu-reply-ack](features/F_20261228_2040_feishu-reply-ack.md) | F | 飞书渠道持有并在停机时排空数字分身回执 | mingo007 | 无独立 D：飞书渠道内部的回执任务管理，沿用主回复和回执路由，不调整跨模块契约。 |
| [F_20261230_1148_feishu-card-finalization](features/F_20261230_1148_feishu-card-finalization.md) | F | 飞书已发送的流式卡片由会话统一收尾 | mingo007 | [D-20261230-1139-feishu-card-finalization](designs/active/D-20261230-1139-feishu-card-finalization/design.md) |
| [F_20261230_1451_feishu-upload-receipt](features/F_20261230_1451_feishu-upload-receipt.md) | F | 飞书上传按打开的文件校验大小并返回回执 | mingo007 | [D-20261230-1442-feishu-upload-receipt](designs/active/D-20261230-1442-feishu-upload-receipt/design.md) |
| [B_20261228_2040_feishu-reply-ack](bugfix/channel_manager/B_20261228_2040_feishu-reply-ack.md) | B | 飞书停止后仍有数字分身回执在运行，迟到的主回复还能追加回执 | mingo007 | 无独立 D：恢复单渠道 stop 清理后台任务的职责，不修改消息或共享协议。 |
| [B_20261230_1148_feishu-card-finalization](bugfix/channel_manager/B_20261230_1148_feishu-card-finalization.md) | B | 飞书卡片写失败漏关及并发收尾重复请求 | mingo007 | [D-20261230-1139-feishu-card-finalization](designs/active/D-20261230-1139-feishu-card-finalization/design.md) |
| [B_20261230_1451_feishu-upload-receipt](bugfix/channel_manager/B_20261230_1451_feishu-upload-receipt.md) | B | 飞书图片回退上传后清理临时文件导致漏发 | mingo007 | [D-20261230-1442-feishu-upload-receipt](designs/active/D-20261230-1442-feishu-upload-receipt/design.md) |
| [S_07_feishu-upload-receipt](specs/channel_manager/S_07_feishu-upload-receipt.md) | S | 飞书异步附件上传回执规约 | mingo007 | — |

<a id="module-channel_manager-im_platforms-wechat"></a>

## channel_manager/im_platforms/wechat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](bugfix/message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |

<a id="module-channel_manager-im_platforms-wecom"></a>

## channel_manager/im_platforms/wecom

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261222_1635_wecom-media-download](features/F_20261222_1635_wecom-media-download.md) | F | 企业微信按媒体类型处理附件下载 | mingo007 | 无独立 D：仅调整企微内部的媒体下载流程，按文件服务约定传递媒体类型，保留现有落盘目录。 |
| [F_20261225_1306_wecom-ack-task-ownership](features/F_20261225_1306_wecom-ack-task-ownership.md) | F | WeCom 数字分身回执任务所有权 | mingo007 | 无独立 D：单渠道内的生命周期归属修复，沿用既有回执语义，不涉及跨模块契约或方案选择，因此无需独立设计。 |
| [S_01_wecom-ack-lifecycle](specs/channel_manager/S_01_wecom-ack-lifecycle.md) | S | WeCom 数字分身回执生命周期规约 | mingo007 | — |

<a id="module-channel_manager-im_platforms-welink"></a>

## channel_manager/im_platforms/welink

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1411_welink-mention-lookup](features/F_20261219_1411_welink-mention-lookup.md) | F | WeLink 历史消息按群、发送者和正文匹配待回复任务 | mingo007 | 无独立 D：单渠道内部查询优化，保持既有消息关联规则及投递协议。 |
| [F_20261219_2017_welink-inbound-media](features/F_20261219_2017_welink-inbound-media.md) | F | 将 WeLink 入站附件下载与文件校验移出事件循环 | mingo007 | 无独立 D：只调整 WeLink 入站附件的内部 I/O 调度和文件选择，不改 CLI、消息协议或游标提交规则。 |
| [F_20261231_0001_welink-live-fanout](features/F_20261231_0001_welink-live-fanout.md) | F | WeLink 共享读取器按当前绑定选择下一位群消息接收者 | mingo007 | 无独立 D：仅修正 WeLink 共享读取器的实例查找时机，沿用既有订阅、待办和运行时视图。 |
| [F_20261231_0010_welink-reader-identity](features/F_20261231_0010_welink-reader-identity.md) | F | WeLink 共享与独立轮询统一检查读账号 | mingo007 | 无独立 D：WeLink 内部轮询检查归位，不新增用户接口或变更协议、凭据及检查点格式。 |
| [B_20261231_0001_welink-live-fanout](bugfix/channel_manager/B_20261231_0001_welink-live-fanout.md) | B | WeLink 分发群消息时仍调用热更新前的助手实例 | mingo007 | 无独立 D：恢复共享读取器对当前绑定和原待办身份的既有约束，不改变配置或存档。 |
| [B_20261231_0010_welink-reader-identity](bugfix/channel_manager/B_20261231_0010_welink-reader-identity.md) | B | WeLink 轮询在 CLI 明确返回其他账号时仍读取历史和重放待办 | mingo007 | 无独立 D：轮询复用既有读账号约束，保留扫码流程、状态解析、缓存间隔和存档格式。 |

<a id="module-channel_manager-im_platforms-xiaoyi"></a>

## channel_manager/im_platforms/xiaoyi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_0046_xiaoyi-orphaned-helpers](features/F_20261223_0046_xiaoyi-orphaned-helpers.md) | F | 删除 XiaoYi 适配器里无调用方的响应构造与图片提取代码 | mingo007 | 无独立 D：纯删除无调用方代码，不改任何在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261228_2117_xiaoyi-push-window-owner](features/F_20261228_2117_xiaoyi-push-window-owner.md) | F | 由小艺用户推送任务连续处理待发批次 | mingo007 | 无独立 D：小艺通道内部修复离线发送任务的生命周期，不改变寻址、协议和失败策略。 |
| [B_20261228_1546_xiaoyi-processing-final](bugfix/channel_manager/B_20261228_1546_xiaoyi-processing-final.md) | B | 小艺处理中快照提前关闭 A2A 任务 | zhongxiaotian | 无独立 D：复用现有整轮结束判定，局部纠正事件分类。 |
| [B_20261228_2117_xiaoyi-push-window-owner](bugfix/channel_manager/B_20261228_2117_xiaoyi-push-window-owner.md) | B | 小艺团队推送在等待 webhook 时收到的新消息无人发送 | mingo007 | 无独立 D：沿用每用户一个推送任务的既有规则，修复任务提前退出与旧任务误清理。 |

<a id="module-channel_manager-protocol-acp"></a>

## channel_manager/protocol/acp

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261211_1715_gateway_message_normalize_event](features/F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261222_2157_acp-prompt-copies](features/F_20261222_2157_acp-prompt-copies.md) | F | ACP 派发 prompt 时复用已隔离的参数和内容块 | mingo007 | 无独立 D：仅优化 ACP 桥接器内部的请求组装，不改变协议、身份、会话绑定或消息字段。 |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [F_20261207_1141_ag_ui_default_access](features/F_20261207_1141_ag_ui_default_access.md) | F | AG-UI 默认启用与开放跨域访问 | Yukuan Jia | 无独立 D：本次是现有 AG-UI 入口默认行为的小范围修正，没有独立设计文档。 |
| [F_20261211_1715_gateway_message_normalize_event](features/F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261222_2014_ag-ui-projection-copies](features/F_20261222_2014_ag-ui-projection-copies.md) | F | AG-UI 流式投影按写入范围隔离状态 | mingo007 | 无独立 D：单模块内减少流式投影重复复制，不改事件、扩展和持久化契约。 |
| [F_20261222_2055_ag-ui-history-index](features/F_20261222_2055_ag-ui-history-index.md) | F | AG-UI 续聊按角色和标识核对宿主历史 | mingo007 | 无独立 D：单模块内调整历史匹配算法，沿用现有 HTTP 错误、消息引用和会话存储约定。 |
| [B_20261207_2050_keepalive_before_acceptance](bugfix/ag_ui/B_20261207_2050_keepalive_before_acceptance.md) | B | AG-UI 受理确认前心跳被误判为业务事件 | Yukuan Jia | 无独立 D：单模块协议流过滤缺陷修复，不改变 AG-UI 公共请求或事件契约。 |
| [B_20261218_1455_ag-ui-terminal-release](bugfix/ag_ui/B_20261218_1455_ag-ui-terminal-release.md) | B | AG-UI 已发送终帧时下一轮仍可能遇到线程占用 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261218_1725_ag-ui-claim-recovery](bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [S_01_http_ingress](specs/ag_ui/S_01_http_ingress.md) | S | AG-UI HTTP 入口规约 | Yukuan Jia | — |

<a id="module-channel_manager-tui"></a>

## channel_manager/tui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261222_2134_tui-dispatched-user-id](features/F_20261222_2134_tui-dispatched-user-id.md) | F | TUI 本地方法统一使用分发时的用户身份 | mingo007 | 无独立 D：沿用现有本地方法分发契约，未改变握手、公开协议或任务归属规则。 |
| [F_20261222_2316_tui-target-socket-resolution](features/F_20261222_2316_tui-target-socket-resolution.md) | F | TUI 与 base 通道共用 delivery/routing_keys 两级目标解析 | mingo007 | 无独立 D：单个私有方法抽取，行为不变、无公开契约与数据形态变化，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261223_1332_tui-forward-method-sets](features/F_20261223_1332_tui-forward-method-sets.md) | F | TUI 用纯转发清单和本地处理例外构造转发集合 | mingo007 | 无独立 D：只调整 TUI 模块内两个既有常量的构造方式，版别、转发与本地响应契约不变。 |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [D-20261229-2304-web-cron-live-response](designs/active/D-20261229-2304-web-cron-live-response/design.md) | D | Web Cron 直播响应持有订阅设计方案 | mingo007 | — |
| [D-20261230-0956-web-registration-lifetime](designs/active/D-20261230-0956-web-registration-lifetime/design.md) | D | Web 主连接注册与退出配对设计方案 | mingo007 | — |
| [F_20261204_0931_agentos_workspace_affinity](features/F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261205_1754_enterprise_user_plane_auth](features/F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [F_20261215_2310_builtin_system_plugins](features/F_20261215_2310_builtin_system_plugins.md) | F | Gateway 如何加载内置系统插件和普通系统插件 | lizhiyuan | 无独立 D：沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。 |
| [F_20261216_1258_enterprise-web-compact-gateway](features/F_20261216_1258_enterprise-web-compact-gateway.md) | F | 企业版 Web 斜杠命令门禁与目录过滤（批次一） | hanxinyang | 无独立 D：无独立 D：按需求实施。 |
| [F_20261217_1211_gateway_web_outbound_flow_control](features/F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261218_2012_web_plaintext_compat](features/F_20261218_2012_web_plaintext_compat.md) | F | WebChannel 在同一端口兼容旧客户端 | zhuyutong | 无独立 D：沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。 |
| [F_20261221_1714_enterprise-web-mcp-gateway](features/F_20261221_1714_enterprise-web-mcp-gateway.md) | F | 企业版 Web /mcp 命令门禁、目录与路由（批次二） | hanxinyang | 无独立 D：无独立 D：按需求实施。 |
| [F_20261222_1049_channel-get-conf-registration](features/F_20261222_1049_channel-get-conf-registration.md) | F | Web 按渠道类型注册配置读取方法 | mingo007 | 无独立 D：仅收敛已有 Web 配置读取方法的注册逻辑，RPC 契约不变。 |
| [F_20261222_1113_channel-set-conf-registration](features/F_20261222_1113_channel-set-conf-registration.md) | F | Web 按渠道类型绑定配置写入方法 | mingo007 | 无独立 D：仅调整既有 Web 配置写入处理器的绑定方式，RPC 契约不变。 |
| [F_20261222_2249_file-picker-dialog-tail-share](features/F_20261222_2249_file-picker-dialog-tail-share.md) | F | 文件选择器对话框后端共用输出收尾与 Linux 参数拼装 | mingo007 | 无独立 D：单模块内对话框输出收尾与 zenity / yad 参数拼装去重，函数名与入参不变，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261223_0007_web-http-outbound-release](features/F_20261223_0007_web-http-outbound-release.md) | F | Web HTTP 处理函数共用请求 Outbound 释放 | mingo007 | 无独立 D：重复的 finally 释放块收敛为共享助手，响应、释放序列与日志逐项不变、无公开契约变化，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261223_1251_web-unary-proxies](features/F_20261223_1251_web-unary-proxies.md) | F | Web 纯透传方法共用单次请求代理注册 | mingo007 | 无独立 D：仅复用 Web 内部代理注册，方法、请求和响应契约不变。 |
| [F_20261223_1325_web-team-target-peers](features/F_20261223_1325_web-team-target-peers.md) | F | Web 响应和事件共用团队投递目标查找 | mingo007 | 无独立 D：仅统一 Web 内两处相同的目标查找，保留各自的请求优先级、未命中回退与协议。 |
| [F_20261223_1340_web-forward-method-sets](features/F_20261223_1340_web-forward-method-sets.md) | F | Web 强制转发和转发后跳过本地处理的清单共用同一组方法 | mingo007 | 无独立 D：只调整 Web 模块内常量构造，保留 Web 和 ACP 的方法集合、版本过滤和本地分发规则。 |
| [F_20261223_1356_web-tk-picker-child](features/F_20261223_1356_web-tk-picker-child.md) | F | Web 目录与单文件选择器共用 Linux Tk 子进程脚本 | mingo007 | 无独立 D：Web 单模块内合并两个 Tk 兜底脚本，不变更公开接口或平台选择策略，无需独立设计。 |
| [F_20261223_1706_web-attachment-budget](features/F_20261223_1706_web-attachment-budget.md) | F | Web 文档和图片预上传共用内联预算逻辑 | mingo007 | 无独立 D：统一 Web 附件预处理，按已有文档识别规则补齐缺省类型的预算判断，不改变请求、上传或持久化契约。 |
| [F_20261223_1722_git-watch-cleanup](features/F_20261223_1722_git-watch-cleanup.md) | F | Git 差异订阅按连接和项目清理时复用移除逻辑 | mingo007 | 无独立 D：仅复用注册表内部的同步清理逻辑，保持订阅协议和轮询生命周期不变。 |
| [F_20261223_1734_git-watch-fingerprints](features/F_20261223_1734_git-watch-fingerprints.md) | F | 同一轮 Git 订阅按会话和来源复用文件列表指纹 | mingo007 | 无独立 D：仅调整轮询内部的重复计算，不改变状态请求、指纹算法或事件契约。 |
| [F_20261223_1752_web-session-clients](features/F_20261223_1752_web-session-clients.md) | F | Web 会话投递共用活跃连接遍历 | mingo007 | 无独立 D：仅复用 Web 内部会话连接的遍历，不改变投递策略、协议或注册表结构。 |
| [F_20261224_1213_web-orphan-delivery-policy](features/F_20261224_1213_web-orphan-delivery-policy.md) | F | Web 响应与事件共用请求断连续投规则 | mingo007 | 无独立 D：Web 模块内部收拢既有投递规则，不改变公开接口、协议或状态结构。 |
| [F_20261224_2158_user-plane-expert-http](features/F_20261224_2158_user-plane-expert-http.md) | F | 企业版用户面专家包路由与上传门禁 | whds5279 | 无独立 D：无独立 D：在既有统一 HTTP 面与专家包白名单契约上新增企业版用户面专家包写接口和上传门禁，不改管理面同步契约；当前契约见 S_02_user_plane_expert_http。 |
| [F_20261225_1334_web-lifecycle-watch-stop-ownership](features/F_20261225_1334_web-lifecycle-watch-stop-ownership.md) | F | Web 与 TUI 生命周期轮询停机归属 | mingo007 | 无独立 D：在现有共享生命周期注册器上补齐任务收尾，并由仅有的两个宿主调用；不新增公共协议、持久化形态或方案取舍，因此无需独立设计。 |
| [F_20261225_1812_extension-forward-drain-ownership](features/F_20261225_1812_extension-forward-drain-ownership.md) | F | 扩展管理转发任务取消收尾 | mingo007 | 无独立 D：单一 helper 的任务所有权修复，不改变管理接口、响应格式或 AgentServer 契约，因此无需独立设计。 |
| [F_20261226_1920_web-maintenance-task-owner](features/F_20261226_1920_web-maintenance-task-owner.md) | F | Web 后台任务统一持有配置刷新与项目预热 | mingo007 | 无独立 D：复用 Web 模块已有任务登记入口，不改变 RPC 和南向契约或停机策略。 |
| [F_20261228_2028_web-cron-request-checks](features/F_20261228_2028_web-cron-request-checks.md) | F | 统一 Web 定时任务的控制器和任务 ID 检查 | mingo007 | 无独立 D：Web 注册函数内部的单模块重构，沿用现有请求和响应契约。 |
| [F_20261228_2225_git-watch-snapshot-sources](features/F_20261228_2225_git-watch-snapshot-sources.md) | F | Git 轮询按项目和会话组装差异快照 | mingo007 | 无独立 D：恢复项目级 current 与会话级 last_turn 的既有分工，不改变 E2A 请求或 Web 事件格式。 |
| [F_20261228_2236_git-watch-project-wakeup](features/F_20261228_2236_git-watch-project-wakeup.md) | F | Git 差异轮询按项目持有唤醒事件 | mingo007 | 无独立 D：注册表内部对齐唤醒与轮询的生命周期，保留项目共享、周期、去抖和协议约定。 |
| [F_20261228_2243_web-test-runtime-isolation](features/F_20261228_2243_web-test-runtime-isolation.md) | F | Web 原生传输与请求分发单测隔离进程级扩展装配 | mingo007 | 无独立 D：仅限定原生传输测试的运行环境，不改变生产路径或扩展契约。 |
| [F_20261228_2302_git-watch-snapshot-order](features/F_20261228_2302_git-watch-snapshot-order.md) | F | Git 订阅按首响完成顺序接收轮询结果 | mingo007 | 无独立 D：在注册表内维护既有先响应后推送的顺序，不改变 Web 事件、指纹格式或 E2A 契约。 |
| [F_20261228_2321_web-config-finite-numbers](features/F_20261228_2321_web-config-finite-numbers.md) | F | Web 探活与微信配置共用有限数解析 | mingo007 | 无独立 D：Web 模块内落实既有数值输入和 BAD_REQUEST 约定，不改各字段范围和配置格式。 |
| [F_20261229_2309_web-cron-live-response](features/F_20261229_2309_web-cron-live-response.md) | F | Web Cron 通知与会话直播共用响应级订阅 | mingo007 | [D-20261229-2304-web-cron-live-response](designs/active/D-20261229-2304-web-cron-live-response/design.md) |
| [F_20261230_0946_web-outbound-send-sync](features/F_20261230_0946_web-outbound-send-sync.md) | F | 快慢连接隔离测试按首帧写入完成同步 | mingo007 | 无独立 D：只修正测试替身的同步点，不变更出站流控实现或对外约定。 |
| [F_20261230_1002_web-registration-lifetime](features/F_20261230_1002_web-registration-lifetime.md) | F | Web 主连接从注册成功起统一收尾 | mingo007 | [D-20261230-0956-web-registration-lifetime](designs/active/D-20261230-0956-web-registration-lifetime/design.md) |
| [F_20261230_1110_workspace-error-isolation](features/F_20261230_1110_workspace-error-isolation.md) | F | Web 工作区异常匹配复用本地能力探测 | mingo007 | 无独立 D：限定既有个人版宿主探测的使用范围，不改变本地或转发路径选择、请求格式与错误契约。 |
| [F_20261230_1116_workspace-refresh-expiry](features/F_20261230_1116_workspace-refresh-expiry.md) | F | 工作区用量刷新按完成时间清理过期尝试 | mingo007 | 无独立 D：只优化单模块内部重试时间索引，既有退避、缓存和转发契约不变。 |
| [F_20261230_1931_web-registration-order](features/F_20261230_1931_web-registration-order.md) | F | Web 重连按物理连接首次注册顺序认领在途回复 | mingo007 | 无独立 D：仅修正 Web 通道内部的连接先后判定，沿用既有续投契约。 |
| [F_20261230_2247_listener-extension-isolation](features/F_20261230_2247_listener-extension-isolation.md) | F | 共享端口监听测试隔离进程级扩展启动 | mingo007 | 无独立 D：单文件测试夹具修复，不改变生产代码、配置或通信契约。 |
| [B_20261202_1401_standalone-enable-result](bugfix/extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |
| [B_20261203_0953_execution-completion-marker](bugfix/message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [B_20261207_1444_team-pause-stream-scope](bugfix/message_handler/B_20261207_1444_team-pause-stream-scope.md) | B | 团队暂停被拒或回包迟到时误撤接收流 | Yoggaboomin | 无独立 D：按任务中已确认的修复方案落实，沿用现有暂停事件与协议。 |
| [B_20261208_0918_welink-bindings-edition-check-at-import](bugfix/channel_manager/web/B_20261208_0918_welink-bindings-edition-check-at-import.md) | B | WeLink 本地接口在并行单测中偶发被判为企业版而拒绝 | yechenzhen | 无独立 D：单模块的测试隔离缺陷修复，WeLink 本地接口的企业版判定规则没有变化，无独立设计。 |
| [B_20261209_1436_enterprise_export_download](bugfix/channel_manager/B_20261209_1436_enterprise_export_download.md) | B | 企业版资产导出下载 400/502，且 HTTP 北向仅企业版挂载 | whds5279 | 无独立 D：企业平面 download 按 token/url 分流，缺路由三元组改为 400，资产 HTTP 北向只在企业版挂载。 |
| [B_20261220_1321_session-delete-completion](bugfix/channel_manager/web/B_20261220_1321_session-delete-completion.md) | B | 会话删除失败时保留上下文，完成快照先到时仍能释放 | mingo007 | 无独立 D：修正既有会话删除结果的判断和轮询时序，不改变 RPC 或事件格式。 |
| [B_20261224_1416_skill-metadata-status](bugfix/channel_manager/web/B_20261224_1416_skill-metadata-status.md) | B | 技能元数据错误在 Web 导入时被映射为 HTTP 500 | zhangmeiliang | 无独立 D：沿用已有技能包输入错误的 HTTP 400 约定，保留 RPC 响应结构。 |
| [B_20261226_2005_websocket-probe-close](bugfix/channel_manager/web/B_20261226_2005_websocket-probe-close.md) | B | 共享端口测试的 WebSocket 探针未发送关闭帧 | mingo007 | 无独立 D：仅修正本地监听测试替身的连接生命周期，不修改 Web 渠道和企业链路策略。 |
| [B_20261228_2218_git-watch-live-delivery](bugfix/channel_manager/web/B_20261228_2218_git-watch-live-delivery.md) | B | Git 共享轮询在退订后仍向旧订阅推送 | mingo007 | 无独立 D：修正注册表内部对已清理订阅的使用，不改变 /ws/git 协议或轮询策略。 |
| [B_20261228_2225_git-watch-snapshot-sources](bugfix/channel_manager/web/B_20261228_2225_git-watch-snapshot-sources.md) | B | 会话摘要覆盖工作区文件导致 Git 轮询推空并漏报 | mingo007 | 无独立 D：仅纠正轮询内部选取状态的来源，保留首次快照、失败降级和事件契约。 |
| [B_20261228_2243_web-test-runtime-isolation](bugfix/channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md) | B | 原生 Web 单测意外启动扩展与本机 CLI，影响 ping 与后续 WSS 停机 | mingo007 | 无独立 D：测试夹具限定原生协议场景，不改变通道启动或请求排空策略。 |
| [B_20261228_2302_git-watch-snapshot-order](bugfix/channel_manager/web/B_20261228_2302_git-watch-snapshot-order.md) | B | Git 旧轮询覆盖切换后的首个文件快照 | mingo007 | 无独立 D：修复注册表内首响和共享轮询交错时错误发布数据的问题，沿用原协议和按层回滚语义。 |
| [B_20261228_2321_web-config-finite-numbers](bugfix/channel_manager/web/B_20261228_2321_web-config-finite-numbers.md) | B | Web 配置转换接受非有限间隔或抛出溢出异常 | mingo007 | 无独立 D：修复现有 Web 配置入口的数值转换，不改变渠道业务规则。 |
| [B_20261229_2115_enterprise-sse-final-before-status](bugfix/channel_manager/web/B_20261229_2115_enterprise-sse-final-before-status.md) | B | 企业版聊天 SSE 在停止状态早到时丢失 chat.final | hanjiahui | 无独立 D：按问题日志中已确认的 9263 修改方案修复企业版 HTTP SSE 收束顺序，不新增独立设计编号。 |
| [B_20261229_2309_web-cron-live-response](bugfix/channel_manager/web/B_20261229_2309_web-cron-live-response.md) | B | Web Cron 直播发送中断后残留订阅和 Redis 桥接 | mingo007 | [D-20261229-2304-web-cron-live-response](designs/active/D-20261229-2304-web-cron-live-response/design.md) |
| [B_20261230_0946_web-outbound-send-sync](bugfix/channel_manager/web/B_20261230_0946_web-outbound-send-sync.md) | B | 出站隔离用例在快连接记录最终帧前误报丢帧 | mingo007 | 无独立 D：测试等待开始信号却断言完成状态，不涉及生产契约。 |
| [B_20261230_1002_web-registration-lifetime](bugfix/channel_manager/web/B_20261230_1002_web-registration-lifetime.md) | B | Web 消息循环前中断遗留路由和写任务 | mingo007 | [D-20261230-0956-web-registration-lifetime](designs/active/D-20261230-0956-web-registration-lifetime/design.md) |
| [B_20261230_1110_workspace-error-isolation](bugfix/channel_manager/web/B_20261230_1110_workspace-error-isolation.md) | B | 工作区转发异常和取消会触发个人版宿主导入 | mingo007 | 无独立 D：修复单模块异常分支绕过现有版本和宿主能力判断的问题，不改变公开接口。 |
| [B_20261230_1931_web-registration-order](bugfix/channel_manager/web/B_20261230_1931_web-registration-order.md) | B | 同一时钟刻度内的 Web 重连无法接收在途回复 | mingo007 | 无独立 D：修复连接注册顺序误判，不改变 Web 协议或消息归属。 |
| [B_20261230_2247_listener-extension-isolation](bugfix/channel_manager/web/B_20261230_2247_listener-extension-isolation.md) | B | 共享端口测试首个连接在扩展冷启动时超时 | mingo007 | 无独立 D：只隔离本地监听测试不需要的扩展启动，不改企业鉴权、监听或扩展生命周期。 |
| [B_20261231_1135_web-file-picker](bugfix/channel_manager/web/B_20261231_1135_web-file-picker.md) | B | 单文件选择器误开父目录且无法按扩展名筛选 | lizhiyuan | 无独立 D：修复现有本地单文件选择器，新增可选筛选参数，沿用原有返回格式，无独立设计文档。 |
| [S_01_user_plane_auth](specs/enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |
| [S_02_user_plane_expert_http](specs/enterprise/S_02_user_plane_expert_http.md) | S | 企业版用户面专家包 HTTP 路径规约 | whds5279 | — |

<a id="module-common"></a>

## common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) | D | 版本化下行帧的单调去重 | liangfuqi | — |
| [F_20261215_2310_builtin_system_plugins](features/F_20261215_2310_builtin_system_plugins.md) | F | Gateway 如何加载内置系统插件和普通系统插件 | lizhiyuan | 无独立 D：沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。 |
| [F_20261221_2102_gateway-logging-rework](features/F_20261221_2102_gateway-logging-rework.md) | F | 网关日志 | hh0205 | 无独立 D：网关与 JiuwenSwarm 使用相同的服务日志目录和消息关联字段。 |
| [F_20261222_2134_tui-dispatched-user-id](features/F_20261222_2134_tui-dispatched-user-id.md) | F | TUI 本地方法统一使用分发时的用户身份 | mingo007 | 无独立 D：沿用现有本地方法分发契约，未改变握手、公开协议或任务归属规则。 |
| [F_20261223_0133_local-env-staged-tip](features/F_20261223_0133_local-env-staged-tip.md) | F | 删除 local_env_config 里无写入方的 staged tip 机制 | mingo007 | 无独立 D：纯删除无调用方的两阶段 tip 机制，不改在用读写路径、导出或契约，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261223_1658_model-default-inference](features/F_20261223_1658_model-default-inference.md) | F | 在已隔离的模型条目上推断默认项 | mingo007 | 无独立 D：仅调整私有推断函数的副本所有权，不改变模型配置契约。 |
| [F_20261224_2158_user-plane-expert-http](features/F_20261224_2158_user-plane-expert-http.md) | F | 企业版用户面专家包路由与上传门禁 | whds5279 | 无独立 D：无独立 D：在既有统一 HTTP 面与专家包白名单契约上新增企业版用户面专家包写接口和上传门禁，不改管理面同步契约；当前契约见 S_02_user_plane_expert_http。 |
| [F_20261228_2205_cli-control-drain](features/F_20261228_2205_cli-control-drain.md) | F | 本机扩展管理入口先排空连接再等待关服 | mingo007 | 无独立 D：恢复 LocalControl 既有的关停宽限期，不改变命令、协议或配置。 |
| [F_20261230_2002_shared-profile-fixtures](features/F_20261230_2002_shared-profile-fixtures.md) | F | 共享 profile 测试先准备卷再验证挂载 | mingo007 | 无独立 D：单文件测试夹具修复，沿用现有业务目录共享和日志本地隔离行为。 |
| [B_20261215_1553_parallel-swarmflow-round](bugfix/cron/B_20261215_1553_parallel-swarmflow-round.md) | B | 同一轮并行运行的 SwarmFlow 工作流提前结束会话 | Yoggaboomin | 无独立 D：在已有轮次完成判定中区分并行工作流，沿用现有事件协议。 |
| [B_20261217_0823_duplicate-processing-status](bugfix/message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261222_1718_harmonyos-startup](bugfix/startup/B_20261222_1718_harmonyos-startup.md) | B | 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时 | zhuyutong | 无独立 D：修复 #471 的启动故障，沿用原有配置和锁标记格式。 |
| [B_20261228_2205_cli-control-drain](bugfix/common/B_20261228_2205_cli-control-drain.md) | B | 本机管理关停等待连接导致排空超时失效 | mingo007 | 无独立 D：修复内部监听与连接清理顺序，保留现有宽限期和授权边界。 |
| [B_20261230_2002_shared-profile-fixtures](bugfix/common/B_20261230_2002_shared-profile-fixtures.md) | B | Windows 默认临时目录中经共享 profile 联接建目录失败 | mingo007 | 无独立 D：只调整共享目录测试数据的准备顺序，不改变迁移、兼容链接或日志契约。 |
| [S_01_harmonyos-compatibility](specs/common/S_01_harmonyos-compatibility.md) | S | Gateway 鸿蒙沙箱启动兼容性规约 | zhuyutong | — |
| [S_01_processing-status-dedup](specs/message_handler/S_01_processing-status-dedup.md) | S | 出站状态帧去重规约 | liangfuqi | — |
| [S_02_user_plane_expert_http](specs/enterprise/S_02_user_plane_expert_http.md) | S | 企业版用户面专家包 HTTP 路径规约 | whds5279 | — |

<a id="module-config"></a>

## config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-0907-cluster-identity-publication](designs/active/D-20261230-0907-cluster-identity-publication/design.md) | D | 集群身份异步读取与缓存发布设计方案 | mingo007 | — |
| [F_20261218_1202_section-write-snapshot](features/F_20261218_1202_section-write-snapshot.md) | F | 配置段写入复用同一次读取的正文、主键和版本 | mingo007 | 无独立 D：配置仓储内部读写路径优化，并为无主键 YAML 替换补充存储层快照条件删除；无独立设计。 |
| [F_20261221_2102_gateway-logging-rework](features/F_20261221_2102_gateway-logging-rework.md) | F | 网关日志 | hh0205 | 无独立 D：网关与 JiuwenSwarm 使用相同的服务日志目录和消息关联字段。 |
| [F_20261224_1638_cluster-identity-repository](features/F_20261224_1638_cluster-identity-repository.md) | F | 集群身份读取直接使用配置域已注入的仓储 | mingo007 | 无独立 D：配置域内部去除对管理面路由包的反向依赖，不改变装配、数据格式或准入契约。 |
| [F_20261230_0912_cluster-identity-publication](features/F_20261230_0912_cluster-identity-publication.md) | F | 集群身份按读库前的缓存对象确认发布资格 | mingo007 | [D-20261230-0907-cluster-identity-publication](designs/active/D-20261230-0907-cluster-identity-publication/design.md) |
| [B_20261230_0912_cluster-identity-publication](bugfix/config/B_20261230_0912_cluster-identity-publication.md) | B | 迟到的集群身份读取覆盖本机已完成的变更 | mingo007 | [D-20261230-0907-cluster-identity-publication](designs/active/D-20261230-0907-cluster-identity-publication/design.md) |

<a id="module-config-channel"></a>

## config/channel

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1131_channel-config-retries](features/F_20261218_1131_channel-config-retries.md) | F | 渠道配置写入共用版本冲突重试流程 | mingo007 | 无独立 D：单模块重构，保持渠道配置接口、存储格式和版本冲突规则。 |

<a id="module-config-enterprise-tables"></a>

## config/enterprise/tables

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261222_2333_enterprise-table-id-column](features/F_20261222_2333_enterprise-table-id-column.md) | F | 企业版表定义共用自增整数主键列 | mingo007 | 无独立 D：声明式列定义去重，表结构逐字段不变、无公开契约与数据形态变化，按 jw-coding-flow 评估无需独立设计。 |
| [B_20261225_1743_team-quota-int32max](bugfix/enterprise/B_20261225_1743_team-quota-int32max.md) | B | 团队配额三参数上限 1000 且 X/Y 无不限制表达 | zmingh | 无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。 |

<a id="module-config-permissions"></a>

## config/permissions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_0202_permissions-typed-writes](features/F_20261223_0202_permissions-typed-writes.md) | F | 删除 permissions_config 仓库无调用方的类型化写方法 | mingo007 | 无独立 D：纯删除零调用方的类型化写方法与其私有校验助手，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。 |

<a id="module-config-user_preference"></a>

## config/user_preference

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1401_preference-insert-on-miss](features/F_20261219_1401_preference-insert-on-miss.md) | F | 复用用户语言偏好首次查询结果 | mingo007 | 无独立 D：单模块内部优化，沿用现有语言解析顺序、存储格式和唯一索引。 |
| [F_20261228_2109_preference-cache-fill](features/F_20261228_2109_preference-cache-fill.md) | F | 区分用户语言缓存回填与显式保存 | mingo007 | 无独立 D：单模块修复缓存未命中后的回填，保留语言解析顺序、存储格式和接口。 |
| [B_20261228_2109_preference-cache-fill](bugfix/config/B_20261228_2109_preference-cache-fill.md) | B | 较早的语言查询在保存完成后把本机缓存改回旧值 | mingo007 | 无独立 D：复用现有缓存锁保护已保存的条目，不改变持久化和公开契约。 |

<a id="module-config_poll"></a>

## config_poll

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-0907-cluster-identity-publication](designs/active/D-20261230-0907-cluster-identity-publication/design.md) | D | 集群身份异步读取与缓存发布设计方案 | mingo007 | — |
| [F_20261224_1947_config-poll-table-order](features/F_20261224_1947_config-poll-table-order.md) | F | 企业配置按处理器注册顺序轮询 | mingo007 | 无独立 D：轮询模块内部复用现有处理器顺序，保留版本表约束、读取顺序和快照语义。 |
| [F_20261230_0912_cluster-identity-publication](features/F_20261230_0912_cluster-identity-publication.md) | F | 集群身份按读库前的缓存对象确认发布资格 | mingo007 | [D-20261230-0907-cluster-identity-publication](designs/active/D-20261230-0907-cluster-identity-publication/design.md) |
| [B_20261230_0912_cluster-identity-publication](bugfix/config/B_20261230_0912_cluster-identity-publication.md) | B | 迟到的集群身份读取覆盖本机已完成的变更 | mingo007 | [D-20261230-0907-cluster-identity-publication](designs/active/D-20261230-0907-cluster-identity-publication/design.md) |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261225-1152-cron-store-migration-capability](designs/active/D-20261225-1152-cron-store-migration-capability/design.md) | D | 由 cron 存储声明启动迁移能力 | mingo007 | — |
| [F_20261204_0931_agentos_workspace_affinity](features/F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261219_1709_cron-replay-expiry](features/F_20261219_1709_cron-replay-expiry.md) | F | 定时任务直播按到期顺序回收空闲回放 | mingo007 | 无独立 D：仅调整进程内回放缓存的过期索引，订阅、TTL 与 Redis 契约不变。 |
| [F_20261221_1007_cron-claim-expiry](features/F_20261221_1007_cron-claim-expiry.md) | F | 定时任务按补发截止时间回收认领记录 | mingo007 | 无独立 D：仅调整调度器进程内的到期索引；生产认领、推送和补发规则不变，非法私有输入显式失败。 |
| [F_20261223_1302_cron-pending-wake-index](features/F_20261223_1302_cron-pending-wake-index.md) | F | Cron 按运行标识查重待执行的唤醒事件 | mingo007 | 无独立 D：仅优化调度器进程内的待执行事件查重，调度与持久化契约不变。 |
| [F_20261223_1347_cron-event-run-state](features/F_20261223_1347_cron-event-run-state.md) | F | 定时任务唤醒和推送共用运行记录初始化 | mingo007 | 无独立 D：只复用调度器内部的运行记录查找和构造，不改事件、持久化或认领规则。 |
| [F_20261224_1721_cron-layered-store-factory](features/F_20261224_1721_cron-layered-store-factory.md) | F | Cron 目录分层与统一存储工厂实施与决策归档 | d-0771 | 无独立 D：基于已确认的目录分层、工厂收敛与接口兼容方案实施，未在仓内另建独立设计提案。 |
| [F_20261224_1936_cron-session-activity](features/F_20261224_1936_cron-session-activity.md) | F | Cron 会话忙态和取消清理共用活动任务筛选规则 | mingo007 | 无独立 D：仅统一调度器内已有的用户、会话和任务存活判断，不改公开接口、取消流程或数据形态。 |
| [F_20261225_1155_cron-store-migration-capability](features/F_20261225_1155_cron-store-migration-capability.md) | F | Cron 启动迁移改由存储能力驱动 | mingo007 | [D-20261225-1152-cron-store-migration-capability](designs/active/D-20261225-1152-cron-store-migration-capability/design.md) |
| [F_20261225_1234_cron-scheduler-background-task-ownership](features/F_20261225_1234_cron-scheduler-background-task-ownership.md) | F | CronScheduler 统一持有并收尾辅助任务 | mingo007 | 无独立 D：仅统一 CronScheduler 内既有辅助异步任务的所有权和停机收尾，不改变调度、执行或持久化契约，无需独立设计。 |
| [F_20261225_1618_cron-controller-input-preparation](features/F_20261225_1618_cron-controller-input-preparation.md) | F | Cron 控制器创建与更新输入准备拆分实施记录 | d-0771 | 无独立 D：按已确认的定时任务控制器输入准备与写后出口拆分方案实施，未在仓内另建独立设计提案。 |
| [F_20261226_1601_cron-scheduler-reload-planning](features/F_20261226_1601_cron-scheduler-reload-planning.md) | F | Cron 调度排期纯函数与重载职责拆分实施记录 | d-0771 | 无独立 D：按已确认的调度排期与重载内部职责收敛方案实施，未在仓内另建独立设计提案。 |
| [F_20261228_1047_cron-event-admission](features/F_20261228_1047_cron-event-admission.md) | F | Cron 事件公共准入与归属重试收敛实施记录 | d-0771 | 无独立 D：按已确认的调度器事件准入收敛方案实施，未在仓内另建独立设计提案。 |
| [F_20261228_1053_cron-schedule-following](features/F_20261228_1053_cron-schedule-following.md) | F | Cron 统一续排入口与事件分派收尾拆分实施记录 | d-0771 | 无独立 D：按已确认的调度器续排收敛与事件分派拆分方案实施，未在仓内另建独立设计提案。 |
| [F_20261229_1823_cron-cancel-notification](features/F_20261229_1823_cron-cancel-notification.md) | F | Cron 取消收尾与可选 Web 提示分离 | mingo007 | 无独立 D：调度器内部还原既有取消语义，不改变通知开关、公开接口、事件或存储契约。 |
| [F_20261229_2315_cron-replay-ownership](features/F_20261229_2315_cron-replay-ownership.md) | F | Cron 直播按订阅队列持有 Redis 回放查询 | mingo007 | 无独立 D：仅在总线内部配对现有回放读取与退订，不改调用方式、回放范围或帧格式。 |
| [B_20261204_1115_etcd_watch_reload_retry](bugfix/cron/B_20261204_1115_etcd_watch_reload_retry.md) | B | 恢复 etcd 定时任务监听的重载重试 | Yoggaboomin | 无独立 D：恢复此前的监听重试行为，沿用 etcd 存储已有的退避机制。 |
| [B_20261204_1517_workspace_result_push_retry](bugfix/cron/B_20261204_1517_workspace_result_push_retry.md) | B | workspace 归属查询失败后重试推送定时任务结果 | Yoggaboomin | 无独立 D：修复既有 workspace 归属过滤中的漏推，沿用当前调度队列，无独立设计。 |
| [B_20261215_1553_parallel-swarmflow-round](bugfix/cron/B_20261215_1553_parallel-swarmflow-round.md) | B | 同一轮并行运行的 SwarmFlow 工作流提前结束会话 | Yoggaboomin | 无独立 D：在已有轮次完成判定中区分并行工作流，沿用现有事件协议。 |
| [B_20261219_1749_cron-redis-publisher](bugfix/cron/B_20261219_1749_cron-redis-publisher.md) | B | 定时任务直播的 Redis 发布任务在排空后退出 | mingo007 | 无独立 D：仅调整进程内串行发布任务的生命周期，不改变订阅接口和 Redis 协议。 |
| [B_20261221_2130_cron-default-project-update](bugfix/cron/B_20261221_2130_cron-default-project-update.md) | B | 默认项目下的定时任务编辑后无法保存 | zhuyutong | 无独立 D：修复默认项目回传时的校验错误，沿用既有接口和存储格式。 |
| [B_20261228_2146_cron-remote-replay-expiry](bugfix/cron/B_20261228_2146_cron-remote-replay-expiry.md) | B | 只接收远端 Cron 直播帧的副本未回收去重记录 | mingo007 | 无独立 D：沿用既有空闲回放过期和订阅隔离规则，不改变帧格式与 Redis 协议。 |
| [B_20261229_1823_cron-cancel-notification](bugfix/cron/B_20261229_1823_cron-cancel-notification.md) | B | Cron 取消时查询存储导致错误写回或重开连接 | mingo007 | 无独立 D：单个调度器内修正取消分类对可选通知的依赖，复用已有生命周期契约。 |
| [B_20261229_2300_cron-reload-cancel-sync](bugfix/cron/B_20261229_2300_cron-reload-cancel-sync.md) | B | Cron 重载测试将远端取消已登记误判为已启动 | mingo007 | 无独立 D：仅修正既有测试时序，不改变重载或任务托管契约。 |
| [B_20261229_2315_cron-replay-ownership](bugfix/cron/B_20261229_2315_cron-replay-ownership.md) | B | Cron 观看者退订后未结束的回放查询仍占用连接 | mingo007 | 无独立 D：总线内部回放任务的所有权修复，沿用当前队列隔离规则。 |
| [S_01_cron-store-capabilities](specs/runtime/S_01_cron-store-capabilities.md) | S | Cron 存储启动迁移判定 | mingo007 | — |
| [S_01_workspace_placement](specs/agentos/S_01_workspace_placement.md) | S | 一体机 workspace 归属规约 | Yoggaboomin | — |

<a id="module-enterprise"></a>

## enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) | D | 企业版用户面认证与准入收进 Gateway 设计方案 | yechenzhen | — |
| [F_20261205_1754_enterprise_user_plane_auth](features/F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [F_20261222_2113_template-create-share](features/F_20261222_2113_template-create-share.md) | F | 14 个企业模板服务共用 create 落库外壳 | mingo007 | 无独立 D：同构 create 流程去重，保留校验顺序、模块内取仓库、落库语义与返回形状；创建日志按检视意见使用仓库名。 |
| [F_20261222_2216_quota-policy-tx-share](features/F_20261222_2216_quota-policy-tx-share.md) | F | 团队配额与 swarmflow 策略语句共用执行骨架 | mingo007 | 无独立 D：同包内两个服务的同构事务骨架去重，方法签名、SQL 与异常语义不变，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261224_1721_cron-layered-store-factory](features/F_20261224_1721_cron-layered-store-factory.md) | F | Cron 目录分层与统一存储工厂实施与决策归档 | d-0771 | 无独立 D：基于已确认的目录分层、工厂收敛与接口兼容方案实施，未在仓内另建独立设计提案。 |
| [F_20261224_2158_user-plane-expert-http](features/F_20261224_2158_user-plane-expert-http.md) | F | 企业版用户面专家包路由与上传门禁 | whds5279 | 无独立 D：无独立 D：在既有统一 HTTP 面与专家包白名单契约上新增企业版用户面专家包写接口和上传门禁，不改管理面同步契约；当前契约见 S_02_user_plane_expert_http。 |
| [B_20261225_1743_team-quota-int32max](bugfix/enterprise/B_20261225_1743_team-quota-int32max.md) | B | 团队配额三参数上限 1000 且 X/Y 无不限制表达 | zmingh | 无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。 |
| [S_01_user_plane_auth](specs/enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |
| [S_02_user_plane_expert_http](specs/enterprise/S_02_user_plane_expert_http.md) | S | 企业版用户面专家包 HTTP 路径规约 | whds5279 | — |

<a id="module-enterprise-capabilities-experts"></a>

## enterprise/capabilities/experts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1552_adx-websocket-connection](features/F_20261223_1552_adx-websocket-connection.md) | F | 一体机托管连接与南向编排解耦 | zhuyutong | 无独立 D：按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。 |

<a id="module-enterprise-config-effective"></a>

## enterprise/config/effective

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1121_effective-config-ttl](features/F_20261218_1121_effective-config-ttl.md) | F | 企业生效配置缓存按写入时间回收过期项 | mingo007 | 无独立 D：单模块内部重构，沿用已有 TTL、并发查询与失效语义。 |
| [B_20261219_1710_effective-config-lock-release](bugfix/enterprise/B_20261219_1710_effective-config-lock-release.md) | B | 企业生效配置缓存的按键锁随最后一个使用者释放 | mingo007 | 无独立 D：沿用 #242 已确认的按键锁引用计数方案，在最新 develop 的缓存基类上合并为单一实现。 |

<a id="module-enterprise-config-manager_config"></a>

## enterprise/config/manager_config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261225_1315_runtime-config-refresh-task-ownership](features/F_20261225_1315_runtime-config-refresh-task-ownership.md) | F | 运行时配置刷新任务所有权 | mingo007 | 无独立 D：单个企业通知模块的引用生命周期修复，不改变防抖、协议或 HTTP 调用，因此无需独立设计。 |
| [B_20261225_1743_team-quota-int32max](bugfix/enterprise/B_20261225_1743_team-quota-int32max.md) | B | 团队配额三参数上限 1000 且 X/Y 无不限制表达 | zmingh | 无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。 |

<a id="module-enterprise-config-manager_config-core-quota"></a>

## enterprise/config/manager_config/core/quota

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1703_workspace-quota-topk](features/F_20261219_1703_workspace-quota-topk.md) | F | 工作区用量按页保留排名后再匹配配额策略 | mingo007 | 无独立 D：仅调整查询内部计算顺序，接口与用量存储契约不变。 |

<a id="module-enterprise-config-manager_config-routers"></a>

## enterprise/config/manager_config/routers

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [S_02_runtime-config-notify](specs/enterprise/S_02_runtime-config-notify.md) | S | 企业运行时配置刷新通知规约 | mingo007 | — |

<a id="module-enterprise-db"></a>

## enterprise/db

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261229-2336-team-store-startup-rollback](designs/active/D-20261229-2336-team-store-startup-rollback/design.md) | D | 团队共享库启动失败时按尝试回收连接线程 | mingo007 | — |
| [D-20261229-2350-team-store-call-deadline](designs/active/D-20261229-2350-team-store-call-deadline/design.md) | D | 区分团队共享库的操作超时和跨线程等待超时 | mingo007 | — |
| [D-20261229-2359-team-store-reconnect-owner](designs/active/D-20261229-2359-team-store-reconnect-owner/design.md) | D | 团队库按超时操作所属连接合并重连 | mingo007 | — |
| [F_20261229_2344_team-store-startup-rollback](features/F_20261229_2344_team-store-startup-rollback.md) | F | 团队共享库启动成功后再发布连接和工作线程 | mingo007 | [D-20261229-2336-team-store-startup-rollback](designs/active/D-20261229-2336-team-store-startup-rollback/design.md) |
| [F_20261229_2354_team-store-call-deadline](features/F_20261229_2354_team-store-call-deadline.md) | F | 团队共享库按跨线程等待结果决定取消与重连 | mingo007 | [D-20261229-2350-team-store-call-deadline](designs/active/D-20261229-2350-team-store-call-deadline/design.md) |
| [F_20261230_0002_team-store-reconnect-owner](features/F_20261230_0002_team-store-reconnect-owner.md) | F | 共享团队库按原连接身份登记唯一重连任务 | mingo007 | [D-20261229-2359-team-store-reconnect-owner](designs/active/D-20261229-2359-team-store-reconnect-owner/design.md) |
| [B_20261229_2344_team-store-startup-rollback](bugfix/enterprise/db/B_20261229_2344_team-store-startup-rollback.md) | B | 团队共享库初始化失败后遗留工作线程和候选连接 | mingo007 | [D-20261229-2336-team-store-startup-rollback](designs/active/D-20261229-2336-team-store-startup-rollback/design.md) |
| [B_20261229_2354_team-store-call-deadline](bugfix/enterprise/db/B_20261229_2354_team-store-call-deadline.md) | B | 团队库已结束的超时查询误触发断开和重连 | mingo007 | [D-20261229-2350-team-store-call-deadline](designs/active/D-20261229-2350-team-store-call-deadline/design.md) |
| [B_20261230_0002_team-store-reconnect-owner](bugfix/enterprise/db/B_20261230_0002_team-store-reconnect-owner.md) | B | 共享团队库并发超时导致重复建连并遗留未接管连接 | mingo007 | [D-20261229-2359-team-store-reconnect-owner](designs/active/D-20261229-2359-team-store-reconnect-owner/design.md) |

<a id="module-enterprise-user_plane_auth"></a>

## enterprise/user_plane_auth

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [D-20261230-1048-user-plane-gate-close](designs/active/D-20261230-1048-user-plane-gate-close/design.md) | D | 企业用户面门禁停机时的连接回收设计方案 | mingo007 | — |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261230_1051_user-plane-gate-close](features/F_20261230_1051_user-plane-gate-close.md) | F | 企业用户面门禁等两项连接收尾后再传递取消和错误 | mingo007 | [D-20261230-1048-user-plane-gate-close](designs/active/D-20261230-1048-user-plane-gate-close/design.md) |
| [B_20261209_1710_user-plane-no-organization-admission](bugfix/enterprise/user_plane_auth/B_20261209_1710_user-plane-no-organization-admission.md) | B | 不属于任何组织的用户被 Gateway 的组织归属核对拒绝 | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [B_20261230_1051_user-plane-gate-close](bugfix/enterprise/user_plane_auth/B_20261230_1051_user-plane-gate-close.md) | B | 身份中心关闭异常或停机取消后遗留 Manager 连接 | mingo007 | [D-20261230-1048-user-plane-gate-close](designs/active/D-20261230-1048-user-plane-gate-close/design.md) |

<a id="module-extensions"></a>

## extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) | D | 企业版用户面认证与准入收进 Gateway 设计方案 | yechenzhen | — |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |

<a id="module-extensions-adx"></a>

## extensions/adx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) | D | 解除托管路由对北向渠道实现的依赖 | mingo007 | — |
| [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) | D | 托管客户端持有断开与最终关停任务 | mingo007 | — |
| [F_20261221_1037_adx-managed-client](features/F_20261221_1037_adx-managed-client.md) | F | 一体机 ADX 南向客户端合并 | zhuyutong | 无独立 D：沿用 GitCode issue 452 已确认的局部重构方案，未另建仓内设计。 |
| [F_20261223_1552_adx-websocket-connection](features/F_20261223_1552_adx-websocket-connection.md) | F | 一体机托管连接与南向编排解耦 | zhuyutong | 无独立 D：按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。 |
| [F_20261225_1045_managed-router-channel-boundary](features/F_20261225_1045_managed-router-channel-boundary.md) | F | 应用层桥接渠道能力并解除托管路由反向依赖 | mingo007 | [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261230_1252_managed-client-shutdown](features/F_20261230_1252_managed-client-shutdown.md) | F | 托管客户端按阶段共享断开与最终关停 | mingo007 | [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) |
| [B_20261230_1252_managed-client-shutdown](bugfix/southbound/B_20261230_1252_managed-client-shutdown.md) | B | 托管客户端关停等待被取消后遗留连接 | mingo007 | [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) |
| [S_02_adx-managed-client](specs/southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |

<a id="module-extensions-agentos"></a>

## extensions/agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) | D | AgentOS 账户吊销订阅设计方案 | yechenzhen | — |
| [D-20261229-1429-revocation-round-isolation](designs/active/D-20261229-1429-revocation-round-isolation/design.md) | D | AgentOS 吊销订阅轮次隔离设计方案 | mingo007 | — |
| [D-20261229-1759-revocation-store-lifecycle](designs/active/D-20261229-1759-revocation-store-lifecycle/design.md) | D | AgentOS 吊销订阅快照客户端生命周期设计方案 | mingo007 | — |
| [F_20261204_0931_agentos_workspace_affinity](features/F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261210_1341_agentos_auth_revocation_subscription](features/F_20261210_1341_agentos_auth_revocation_subscription.md) | F | AgentOS 账户吊销订阅实施与决策归档 | yechenzhen | [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261229_1435_revocation-round-isolation](features/F_20261229_1435_revocation-round-isolation.md) | F | AgentOS 吊销订阅轮次隔离实施与决策归档 | mingo007 | [D-20261229-1429-revocation-round-isolation](designs/active/D-20261229-1429-revocation-round-isolation/design.md) |
| [F_20261229_1810_revocation-store-lifecycle](features/F_20261229_1810_revocation-store-lifecycle.md) | F | AgentOS 吊销订阅快照客户端生命周期实施记录 | mingo007 | [D-20261229-1759-revocation-store-lifecycle](designs/active/D-20261229-1759-revocation-store-lifecycle/design.md) |
| [B_20261218_1027_agent-image-not-found](bugfix/southbound/B_20261218_1027_agent-image-not-found.md) | B | 第三方 Agent 镜像缺失被标记为可重试 | zhuyutong | 无独立 D：修正创建前的错误分类，沿用现有运行时清理机制。 |
| [B_20261229_1050_revocation-task-finalization](bugfix/agentos/B_20261229_1050_revocation-task-finalization.md) | B | 吊销订阅任务收尾阻断 Python 3.14 严格导入 | mingo007 | [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [B_20261229_1057_revocation-job-drain](bugfix/agentos/B_20261229_1057_revocation-job-drain.md) | B | 吊销清理等待已完成任务时占住事件循环 | mingo007 | [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [B_20261229_1435_revocation-round-isolation](bugfix/agentos/B_20261229_1435_revocation-round-isolation.md) | B | 吊销订阅旧轮回调迟到后继续处理过期记录 | mingo007 | [D-20261229-1429-revocation-round-isolation](designs/active/D-20261229-1429-revocation-round-isolation/design.md) |
| [B_20261229_1442_revocation-reconnect-step](bugfix/agentos/B_20261229_1442_revocation-reconnect-step.md) | B | AgentOS 吊销订阅就绪后断流误选末档重连间隔 | mingo007 | [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [B_20261229_1810_revocation-store-lifecycle](bugfix/agentos/B_20261229_1810_revocation-store-lifecycle.md) | B | AgentOS 吊销订阅停止后快照客户端未关闭 | mingo007 | [D-20261229-1759-revocation-store-lifecycle](designs/active/D-20261229-1759-revocation-store-lifecycle/design.md) |
| [S_01_workspace_placement](specs/agentos/S_01_workspace_placement.md) | S | 一体机 workspace 归属规约 | Yoggaboomin | — |
| [S_02_adx-managed-client](specs/southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |
| [S_02_auth_revocation_subscription](specs/agentos/S_02_auth_revocation_subscription.md) | S | AgentOS 账户吊销订阅规约 | yechenzhen | — |

<a id="module-extensions-agentos-agentos_router"></a>

## extensions/agentos/agentos_router

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-1236-agentos-iam-transport-close](designs/active/D-20261230-1236-agentos-iam-transport-close/design.md) | D | AgentOS 认证器接入托管客户端关停 | mingo007 | — |
| [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) | D | 托管客户端持有断开与最终关停任务 | mingo007 | — |
| [F_20261230_1242_agentos-iam-transport-close](features/F_20261230_1242_agentos-iam-transport-close.md) | F | AgentOS 认证器随托管客户端释放 IAM 连接 | mingo007 | [D-20261230-1236-agentos-iam-transport-close](designs/active/D-20261230-1236-agentos-iam-transport-close/design.md) |
| [F_20261230_1252_managed-client-shutdown](features/F_20261230_1252_managed-client-shutdown.md) | F | 托管客户端按阶段共享断开与最终关停 | mingo007 | [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) |
| [B_20261230_1242_agentos-iam-transport-close](bugfix/agentos/B_20261230_1242_agentos-iam-transport-close.md) | B | AgentOS 扩展正常关停遗留 IAM 长连接 | mingo007 | [D-20261230-1236-agentos-iam-transport-close](designs/active/D-20261230-1236-agentos-iam-transport-close/design.md) |
| [B_20261230_1252_managed-client-shutdown](bugfix/southbound/B_20261230_1252_managed-client-shutdown.md) | B | 托管客户端关停等待被取消后遗留连接 | mingo007 | [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) |

<a id="module-extensions-redis"></a>

## extensions/redis

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261229-2247-redis-service-lifetime](designs/active/D-20261229-2247-redis-service-lifetime/design.md) | D | 企业服务图的 Redis 生命周期设计方案 | mingo007 | — |
| [F_20261229_2243_redis-subscription-lifetime](features/F_20261229_2243_redis-subscription-lifetime.md) | F | 内置 Redis 客户端覆盖订阅全程的连接回收 | mingo007 | 无独立 D：单一异步迭代器内配对资源的取得与释放，不改变接口、帧内容或重连决策。 |
| [F_20261229_2254_redis-service-lifetime](features/F_20261229_2254_redis-service-lifetime.md) | F | 企业服务图接管 Redis 运行时的回滚与停止 | mingo007 | [D-20261229-2247-redis-service-lifetime](designs/active/D-20261229-2247-redis-service-lifetime/design.md) |
| [B_20261229_2243_redis-subscription-lifetime](bugfix/extensions/B_20261229_2243_redis-subscription-lifetime.md) | B | 订阅或退订中断后 Redis 连接未归还 | mingo007 | 无独立 D：在内置客户端内修正已有订阅资源的释放边界，不修改 Redis 或实时流契约。 |
| [B_20261229_2254_redis-service-lifetime](bugfix/application/B_20261229_2254_redis-service-lifetime.md) | B | 企业服务图退出后仍保留 Redis 客户端和健康任务 | mingo007 | [D-20261229-2247-redis-service-lifetime](designs/active/D-20261229-2247-redis-service-lifetime/design.md) |
| [S_01_redis-service-lifetime](specs/application/S_01_redis-service-lifetime.md) | S | 服务图 Redis 生命周期规约 | mingo007 | — |

<a id="module-extensions-runtime_management_extension"></a>

## extensions/runtime_management_extension

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261205_1754_enterprise_user_plane_auth](features/F_20261205_1754_enterprise_user_plane_auth.md) | F | 企业版用户面认证与准入收进 Gateway | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [S_01_user_plane_auth](specs/enterprise/S_01_user_plane_auth.md) | S | 企业版用户面认证与准入规约 | yechenzhen | — |

<a id="module-extensions-sdk"></a>

## extensions/sdk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261222_2259_sdk-catalogue-dict-prune](features/F_20261222_2259_sdk-catalogue-dict-prune.md) | F | SDK 目录卡片与详情共用空字段裁剪规则 | mingo007 | 无独立 D：两个公开 SPI 模块里 4 处逐字相同的裁剪循环收敛为 base 的一个私有助手，输出与键序不变，按 jw-coding-flow 评估无需独立设计。 |

<a id="module-extensions_v2"></a>

## extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261229-2144-extension-shutdown-drain](designs/active/D-20261229-2144-extension-shutdown-drain/design.md) | D | 扩展装配停机时完整收回本轮资源 | mingo007 | — |
| [D-20261229-2156-extension-build-lifetime](designs/active/D-20261229-2156-extension-build-lifetime/design.md) | D | 按构建结果划分扩展内置处理器的清理责任 | mingo007 | — |
| [D-20261229-2223-extension-member-sync-stop](designs/active/D-20261229-2223-extension-member-sync-stop/design.md) | D | Gateway 成员同步停机顺序设计方案 | mingo007 | — |
| [F_20261211_1715_gateway_message_normalize_event](features/F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261215_2310_builtin_system_plugins](features/F_20261215_2310_builtin_system_plugins.md) | F | Gateway 如何加载内置系统插件和普通系统插件 | lizhiyuan | 无独立 D：沿用 Gateway 扩展运行时规约，在现有加载流程中读取应用准备的安装记录。 |
| [F_20261223_0150_orphaned-hub-client](features/F_20261223_0150_orphaned-hub-client.md) | F | 删除已无调用方的 Gateway SkillHub 客户端模块 | mingo007 | 无独立 D：纯删除无调用方的模块与其单测，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261224_1746_business-invocation-scope](features/F_20261224_1746_business-invocation-scope.md) | F | V2 业务调用作用域与流登记解耦 | mingo007 | 无独立 D：单模块内部依赖方向调整，沿用既有业务事件、Ops 与流生命周期契约，无独立设计。 |
| [F_20261225_1812_extension-forward-drain-ownership](features/F_20261225_1812_extension-forward-drain-ownership.md) | F | 扩展管理转发任务取消收尾 | mingo007 | 无独立 D：单一 helper 的任务所有权修复，不改变管理接口、响应格式或 AgentServer 契约，因此无需独立设计。 |
| [F_20261228_2133_extension-install-rollback](features/F_20261228_2133_extension-install-rollback.md) | F | 由装配层回收未交接的 Gateway 扩展运行时 | mingo007 | 无独立 D：沿用 S_01 的单例与关闭职责，补齐初始化异常路径。 |
| [F_20261229_2148_extension-shutdown-drain](features/F_20261229_2148_extension-shutdown-drain.md) | F | 装配层等待扩展 CLI 与运行时分别完成停机 | mingo007 | [D-20261229-2144-extension-shutdown-drain](designs/active/D-20261229-2144-extension-shutdown-drain/design.md) |
| [F_20261229_2202_extension-build-lifetime](features/F_20261229_2202_extension-build-lifetime.md) | F | 扩展构建处理器随总线冻结，普通处理器仍逐项注销 | mingo007 | [D-20261229-2156-extension-build-lifetime](designs/active/D-20261229-2156-extension-build-lifetime/design.md) |
| [F_20261229_2217_extension-symlink-fixtures](features/F_20261229_2217_extension-symlink-fixtures.md) | F | 隔离扩展文件测试的符号链接前置条件 | mingo007 | 无独立 D：仅调整扩展测试准备，不改变路径检查、生产接口或数据形态。 |
| [F_20261229_2228_extension-member-sync-stop](features/F_20261229_2228_extension-member-sync-stop.md) | F | 运行时停止接收成员同步并等待当前同步结束 | mingo007 | [D-20261229-2223-extension-member-sync-stop](designs/active/D-20261229-2223-extension-member-sync-stop/design.md) |
| [F_20261230_1057_browser-bridge-test-data](features/F_20261230_1057_browser-bridge-test-data.md) | F | 浏览器桥单测统一从用例临时目录启动扩展运行时 | mingo007 | 无独立 D：复用已有测试配置，保留生产数据位置、应用激活和请求分派规则。 |
| [B_20261202_1401_standalone-enable-result](bugfix/extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |
| [B_20261221_1623_theme-surface-slots](bugfix/extensions_v2/B_20261221_1623_theme-surface-slots.md) | B | 外观包无法设置侧栏、悬停和对话气泡的颜色 | Song Haoran | 无独立 D：在 S_08 已有的 tokens 白名单上增加变量，配色部件与快照格式不变；产品取舍记录在本文。 |
| [B_20261223_1725_popup-surface-slot](bugfix/extensions_v2/B_20261223_1725_popup-surface-slot.md) | B | 外观包无法设置弹出层的颜色 | Song Haoran | 无独立 D：在 S_08 已有的 tokens 白名单上增加一个变量，配色部件与快照格式不变。 |
| [B_20261228_1214_bundle-member-switches](bugfix/extensions_v2/B_20261228_1214_bundle-member-switches.md) | B | 组合包重新启用时 Gateway 成员未恢复 | lizhiyuan | 无独立 D：沿用 S_01 的安装记录和运行报告约定，修正释放实例时对成员开关的写入。 |
| [B_20261228_1215_presentation-ready](bugfix/extensions_v2/B_20261228_1215_presentation-ready.md) | B | 没有应用形态插件时页面就绪通知被误转发 | lizhiyuan | 无独立 D：沿用 S_11 的槽位归属和 WebUI 既有回执，不新增协议。 |
| [B_20261228_2133_extension-install-rollback](bugfix/extensions_v2/B_20261228_2133_extension-install-rollback.md) | B | 扩展初始化中断后遗留运行时或包存储绑定 | mingo007 | 无独立 D：修复既有装配失败降级与单例释放流程，不改公开接口。 |
| [B_20261228_2139_cli-install-forwarding](bugfix/extensions_v2/B_20261228_2139_cli-install-forwarding.md) | B | 本机 CLI 安装处理器取消后转发任务仍在运行 | mingo007 | 无独立 D：落实 S_01 已有的组合包转发任务清理规则，不改安装协议。 |
| [B_20261229_2145_extension-shutdown-drain](bugfix/extensions_v2/B_20261229_2145_extension-shutdown-drain.md) | B | 关闭本机 CLI 失败或停机被取消后丢失扩展运行时 | mingo007 | [D-20261229-2144-extension-shutdown-drain](designs/active/D-20261229-2144-extension-shutdown-drain/design.md) |
| [B_20261229_2158_extension-build-lifetime](bugfix/extensions_v2/B_20261229_2158_extension-build-lifetime.md) | B | 正常停机误注销冻结处理器，注册中断却漏回滚 | mingo007 | [D-20261229-2156-extension-build-lifetime](designs/active/D-20261229-2156-extension-build-lifetime/design.md) |
| [B_20261229_2217_extension-symlink-fixtures](bugfix/extensions_v2/B_20261229_2217_extension-symlink-fixtures.md) | B | Windows 无创建链接权限时扩展测试未到达业务断言 | mingo007 | 无独立 D：单个测试目录的环境依赖隔离，不修改扩展运行时。 |
| [B_20261229_2228_extension-member-sync-stop](bugfix/extensions_v2/B_20261229_2228_extension-member-sync-stop.md) | B | 在途成员同步在运行时关闭后重新创建重试 | mingo007 | [D-20261229-2223-extension-member-sync-stop](designs/active/D-20261229-2223-extension-member-sync-stop/design.md) |
| [B_20261230_1057_browser-bridge-test-data](bugfix/extensions_v2/B_20261230_1057_browser-bridge-test-data.md) | B | 浏览器桥单测向工作目录的宿主外观记录追加测试包 | mingo007 | 无独立 D：单个测试模块漏传已有数据目录参数，不改变运行时契约。 |

<a id="module-extensions_v2-handler_ops"></a>

## extensions_v2/handler_ops

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [S_02_adx-managed-client](specs/southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |

<a id="module-extensions_v2-management"></a>

## extensions_v2/management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1804_extension-record-updates](features/F_20261223_1804_extension-record-updates.md) | F | 扩展安装状态更新只声明变化字段 | mingo007 | 无独立 D：仅在扩展管理内部复用冻结记录，不改变共享文件格式、持锁范围或激活规则。 |
| [F_20261229_2235_extension-conflict-retry-stop](features/F_20261229_2235_extension-conflict-retry-stop.md) | F | 在释放处理器之前回收包管理器的冲突重试 | mingo007 | 无独立 D：单个包管理器落实已有停机职责，不改变冲突处理策略、共享报告格式或对外接口。 |
| [B_20261229_2235_extension-conflict-retry-stop](bugfix/extensions_v2/B_20261229_2235_extension-conflict-retry-stop.md) | B | 冲突重试在处理器释放后仍可刷新共享诊断 | mingo007 | 无独立 D：修正同一管理器的后台任务关闭时点，不新增跨宿主契约。 |

<a id="module-extensions_v2-webui"></a>

## extensions_v2/webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261229_2208_upload-preparation-owner](features/F_20261229_2208_upload-preparation-owner.md) | F | 由上传准备请求负责签发前的目录清理 | mingo007 | 无独立 D：TransferManager 的单模块资源归属修复，沿用既有上传协议及 S_10 不变量。 |
| [B_20261229_2208_upload-preparation-owner](bugfix/extensions_v2/B_20261229_2208_upload-preparation-owner.md) | B | 上传准备与后台撤销重复删除同一目录 | mingo007 | 无独立 D：落实 S_10 第 6 节既有错误码、并发限额与目录清理职责，单模块修复。 |

<a id="module-gateway_lock-py"></a>

## gateway_lock.py

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261230_2023_windows-holder-probe](features/F_20261230_2023_windows-holder-probe.md) | F | Windows 工作区锁预检直接查询 PID | mingo007 | 无独立 D：沿用现有 PID 存活与系统锁双重判定，仅替换 Windows 的内部探测实现。 |
| [B_20261230_2023_windows-holder-probe](bugfix/startup/B_20261230_2023_windows-holder-probe.md) | B | Windows 进程查询失败时漏报存活的工作区锁持有者 | mingo007 | 无独立 D：仅修复 Windows 上已有持锁诊断的进程检查，系统锁与标记契约不变。 |

<a id="module-health_check"></a>

## health_check

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261228_2314_health-check-lifecycle](features/F_20261228_2314_health-check-lifecycle.md) | F | 探活服务统一管理启停和热更新 | mingo007 | 无独立 D：在单个服务实例内落实已有启停和配置重启约定，不改 Web API、配置格式和探活协议。 |
| [B_20261228_2314_health-check-lifecycle](bugfix/health_check/B_20261228_2314_health-check-lifecycle.md) | B | 探活热更新与启停交错后丢失任务句柄 | mingo007 | 无独立 D：修复探活服务实例内部的任务归属和配置切换时序。 |

<a id="module-heartbeat"></a>

## heartbeat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261222_1312_heartbeat-job-request](features/F_20261222_1312_heartbeat-job-request.md) | F | Heartbeat 代理统一按任务 ID 组装请求 | mingo007 | 无独立 D：单模块内部去重，保留现有代理接口、请求字段和异常语义。 |
| [F_20261222_2005_heartbeat-job-rpc-share](features/F_20261222_2005_heartbeat-job-rpc-share.md) | F | TUI 与 Web 共用 heartbeat.job.* RPC 适配 | mingo007 | 无独立 D：两侧同构处理器去重，不改公开契约、错误码、payload 与异常语义；渠道差异按参数显式保留。 |

<a id="module-hooks"></a>

## hooks

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261217_2215_hook-command-injection](bugfix/hooks/B_20261217_2215_hook-command-injection.md) | B | Hook command 配置命令注入修复记录 | zhangzj | 无独立 D：明确的安全缺陷修复，无独立设计文档。 |

<a id="module-message_handler"></a>

## message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261210-0927-gateway-forwarding-perf](designs/active/D-20261210-0927-gateway-forwarding-perf/design.md) | D | Gateway 转发性能基线设计 | Yoggaboomin | — |
| [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) | D | 版本化下行帧的单调去重 | liangfuqi | — |
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [F_20261211_1715_gateway_message_normalize_event](features/F_20261211_1715_gateway_message_normalize_event.md) | F | Gateway 消息规范化事件边界纵切 | GuoRen868 | 无独立 D：从既有 13 事件边界候选中抽取单个事件纵切，未单独建立设计文档；事件契约与运行时约束以 business_models.py / business_runtime.py 为准。 |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261222_2138_message-handler-team-ptc-guards](features/F_20261222_2138_message-handler-team-ptc-guards.md) | F | message_handler 的 team 与 PTC 守卫共用实现 | mingo007 | 无独立 D：两族守卫的同构实现去重，保留同名方法与签名，判定、应答、trace 与日志不变。 |
| [F_20261223_1402_message-mode-rejection-events](features/F_20261223_1402_message-mode-rejection-events.md) | F | Team 与 PTC 模式拒绝回包共用事件发布逻辑 | mingo007 | 无独立 D：MessageHandler 内部复用四条模式拒绝路径的回包逻辑，判断顺序和事件契约不变，无需独立设计。 |
| [F_20261225_1214_message-handler-background-task-ownership](features/F_20261225_1214_message-handler-background-task-ownership.md) | F | MessageHandler 统一持有并收尾后台任务 | mingo007 | 无独立 D：仅统一既有 MessageHandler 内部后台任务的所有权，不改变外部接口、任务语义或数据形态，无需独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261228_2058_message-stream-consumer-close](features/F_20261228_2058_message-stream-consumer-close.md) | F | MessageHandler 在消费中断时等待南向流关闭 | mingo007 | 无独立 D：单模块收回自己消费的迭代器的关闭责任，沿用客户端异步迭代接口和异常处理约定。 |
| [B_20261203_0953_execution-completion-marker](bugfix/message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [B_20261207_1444_team-pause-stream-scope](bugfix/message_handler/B_20261207_1444_team-pause-stream-scope.md) | B | 团队暂停被拒或回包迟到时误撤接收流 | Yoggaboomin | 无独立 D：按任务中已确认的修复方案落实，沿用现有暂停事件与协议。 |
| [B_20261217_0823_duplicate-processing-status](bugfix/message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261220_1152_persistent-round-terminal](bugfix/message_handler/B_20261220_1152_persistent-round-terminal.md) | B | 持久团队流第二轮结束状态被上一轮去重记录拦截 | wangxiaolong100 | [D-20261217-0115-processing-status-dedup](designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261228_2058_message-stream-consumer-close](bugfix/message_handler/B_20261228_2058_message-stream-consumer-close.md) | B | 消息发布中断后南向流仍停在上一帧 | mingo007 | 无独立 D：仅补齐已有后台消费者的流释放，不改变消息格式、取消协议或会话终态规则。 |
| [B_20261229_2115_enterprise-sse-final-before-status](bugfix/channel_manager/web/B_20261229_2115_enterprise-sse-final-before-status.md) | B | 企业版聊天 SSE 在停止状态早到时丢失 chat.final | hanjiahui | 无独立 D：按问题日志中已确认的 9263 修改方案修复企业版 HTTP SSE 收束顺序，不新增独立设计编号。 |
| [B_20261230_1829_inline-text-bytes](bugfix/message_handler/B_20261230_1829_inline-text-bytes.md) | B | Windows 文本写入重复转换内联附件测试的 CRLF | mingo007 | 无独立 D：仅固定测试输入字节，不修改附件读取和转发契约。 |
| [S_01_processing-status-dedup](specs/message_handler/S_01_processing-status-dedup.md) | S | 出站状态帧去重规约 | liangfuqi | — |

<a id="module-resources"></a>

## resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_0929_agentos-ssh-default-off](bugfix/application/B_20261230_0929_agentos-ssh-default-off.md) | B | AgentOS 模板开启 SSH，省略开关时端口配置也会触发监听 | gcw_3GcDk5mt | 无独立 D：修正现有 SSH 布尔开关的模板和缺省行为，沿用原有渠道生命周期。 |

<a id="module-routing"></a>

## routing

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261210-0927-gateway-forwarding-perf](designs/active/D-20261210-0927-gateway-forwarding-perf/design.md) | D | Gateway 转发性能基线设计 | Yoggaboomin | — |
| [D-20261210-1341-agentos-auth-revocation](designs/active/D-20261210-1341-agentos-auth-revocation/design.md) | D | AgentOS 账户吊销订阅设计方案 | yechenzhen | — |
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [D-20261230-1010-ws-writer-drain-lifetime](designs/active/D-20261230-1010-ws-writer-drain-lifetime/design.md) | D | WebSocket 写任务与队列成对回收设计方案 | mingo007 | — |
| [F_20261204_0931_agentos_workspace_affinity](features/F_20261204_0931_agentos_workspace_affinity.md) | F | 一体机 Gateway 按 workspace 接入和排程 | Yoggaboomin | 无独立 D：依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。 |
| [F_20261217_1211_gateway_web_outbound_flow_control](features/F_20261217_1211_gateway_web_outbound_flow_control.md) | F | Gateway WebSocket 出站流控第一阶段实施记录 | yechenzhen | D-20261217-0919-gateway-web-outbound-flow-control（非本仓或待定位） |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261218_1510_session-subscription-index](features/F_20261218_1510_session-subscription-index.md) | F | 共享会话按订阅编号和连接定位注销目标 | mingo007 | 无独立 D：仅调整进程内订阅表的查找与清理方式，沿用现有注册、退出和投递契约。 |
| [F_20261219_1952_ws-routing-membership](features/F_20261219_1952_ws-routing-membership.md) | F | 按 WebSocket 连接索引逻辑路由 | mingo007 | 无独立 D：只调整共享通道的逻辑路由索引，不改物理寻址、出站队列或协议。 |
| [F_20261219_2024_interaction-single-scan](features/F_20261219_2024_interaction-single-scan.md) | F | 用一次目录扫描完成待回复追问查找和过期清理 | mingo007 | 无独立 D：优化 PendingInteraction 的内部读取路径，保留生产调用接口，不修改追问文件格式或渠道投递协议。 |
| [F_20261222_2134_tui-dispatched-user-id](features/F_20261222_2134_tui-dispatched-user-id.md) | F | TUI 本地方法统一使用分发时的用户身份 | mingo007 | 无独立 D：沿用现有本地方法分发契约，未改变握手、公开协议或任务归属规则。 |
| [F_20261222_2316_tui-target-socket-resolution](features/F_20261222_2316_tui-target-socket-resolution.md) | F | TUI 与 base 通道共用 delivery/routing_keys 两级目标解析 | mingo007 | 无独立 D：单个私有方法抽取，行为不变、无公开契约与数据形态变化，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261223_1316_tui-disconnect-holder-checks](features/F_20261223_1316_tui-disconnect-holder-checks.md) | F | TUI 断连取消检查按会话复用持有状态 | mingo007 | 无独立 D：仅在一次同步过滤中复用查询结果，不改变协议、会话归属或延迟取消策略。 |
| [F_20261223_1552_adx-websocket-connection](features/F_20261223_1552_adx-websocket-connection.md) | F | 一体机托管连接与南向编排解耦 | zhuyutong | 无独立 D：按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。 |
| [F_20261224_1535_retire-websocket-client](features/F_20261224_1535_retire-websocket-client.md) | F | 退役 WebSocket 兼容客户端并明确南向发送契约 | zhuyutong | 无独立 D：沿用 GitCode 议题 477 已确认的第三阶段，未另建独立设计。 |
| [F_20261225_1334_web-lifecycle-watch-stop-ownership](features/F_20261225_1334_web-lifecycle-watch-stop-ownership.md) | F | Web 与 TUI 生命周期轮询停机归属 | mingo007 | 无独立 D：在现有共享生命周期注册器上补齐任务收尾，并由仅有的两个宿主调用；不新增公共协议、持久化形态或方案取舍，因此无需独立设计。 |
| [F_20261230_1017_ws-writer-drain-lifetime](features/F_20261230_1017_ws-writer-drain-lifetime.md) | F | WebSocket 写任务与队列在取消时成对回收 | mingo007 | [D-20261230-1010-ws-writer-drain-lifetime](designs/active/D-20261230-1010-ws-writer-drain-lifetime/design.md) |
| [B_20261218_1725_ag-ui-claim-recovery](bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261230_1017_ws-writer-drain-lifetime](bugfix/routing/B_20261230_1017_ws-writer-drain-lifetime.md) | B | WebSocket 排空期间中断遗留队列或误取消注销 | mingo007 | [D-20261230-1010-ws-writer-drain-lifetime](designs/active/D-20261230-1010-ws-writer-drain-lifetime/design.md) |

<a id="module-runtime"></a>

## runtime

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_0216_runtime-event-dataclass](features/F_20261223_0216_runtime-event-dataclass.md) | F | 删除 runtime/events 中零消费方的 RuntimeEvent 数据类 | mingo007 | 无独立 D：纯删除零消费方的数据类与其工厂方法，保留在用常量，不改在用路径、导出或契约，按 jw-coding-flow 评估无需独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |

<a id="module-runtime-cron"></a>

## runtime/cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261225-1152-cron-store-migration-capability](designs/active/D-20261225-1152-cron-store-migration-capability/design.md) | D | 由 cron 存储声明启动迁移能力 | mingo007 | — |
| [F_20261219_1738_cron-etcd-migration-delta](features/F_20261219_1738_cron-etcd-migration-delta.md) | F | 定时任务只回写需要迁移且版本未变的 etcd 记录 | mingo007 | 无独立 D：沿用现有模式推断和版本条件写接口，不改变任务格式或公开契约。 |
| [F_20261223_1744_cron-job-builder](features/F_20261223_1744_cron-job-builder.md) | F | Cron 统一使用 build_cron_job 构建任务 | mingo007 | 无独立 D：移除文件后端的 build_job 浅封装，共享构建函数更名为 build_cron_job；参数契约和存储格式不变。 |
| [F_20261224_1721_cron-layered-store-factory](features/F_20261224_1721_cron-layered-store-factory.md) | F | Cron 目录分层与统一存储工厂实施与决策归档 | d-0771 | 无独立 D：基于已确认的目录分层、工厂收敛与接口兼容方案实施，未在仓内另建独立设计提案。 |
| [F_20261225_1155_cron-store-migration-capability](features/F_20261225_1155_cron-store-migration-capability.md) | F | Cron 启动迁移改由存储能力驱动 | mingo007 | [D-20261225-1152-cron-store-migration-capability](designs/active/D-20261225-1152-cron-store-migration-capability/design.md) |
| [S_01_cron-store-capabilities](specs/runtime/S_01_cron-store-capabilities.md) | S | Cron 存储启动迁移判定 | mingo007 | — |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261230_1101_import-guard-source-encoding](features/F_20261230_1101_import-guard-source-encoding.md) | F | 反向依赖守卫按 Python 源码规则识别编码 | mingo007 | 无独立 D：仅修正既有 AST 守卫的源码输入，不改变依赖规则、命令参数、基线键或报告格式。 |
| [B_20261230_1101_import-guard-source-encoding](bugfix/scripts/B_20261230_1101_import-guard-source-encoding.md) | B | UTF-8 BOM 误报让反向依赖守卫看不到文件内的导入 | mingo007 | 无独立 D：修正单个工具对合法 Python 源文件的解析，不扩展允许的依赖或基线。 |

<a id="module-scripts-gateway_perf"></a>

## scripts/gateway_perf

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261210_1117_gateway_forwarding_perf](features/F_20261210_1117_gateway_forwarding_perf.md) | F | Gateway 转发压测工具实施记录 | Yoggaboomin | [D-20261210-0927-gateway-forwarding-perf](designs/active/D-20261210-0927-gateway-forwarding-perf/design.md) |

<a id="module-southbound"></a>

## southbound

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261210-0927-gateway-forwarding-perf](designs/active/D-20261210-0927-gateway-forwarding-perf/design.md) | D | Gateway 转发性能基线设计 | Yoggaboomin | — |
| [F_20261224_1535_retire-websocket-client](features/F_20261224_1535_retire-websocket-client.md) | F | 退役 WebSocket 兼容客户端并明确南向发送契约 | zhuyutong | 无独立 D：沿用 GitCode 议题 477 已确认的第三阶段，未另建独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |

<a id="module-southbound-control"></a>

## southbound/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [B_20261218_1725_ag-ui-claim-recovery](bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-southbound-data"></a>

## southbound/data

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-1155-southbound-pool-retirement](designs/active/D-20261230-1155-southbound-pool-retirement/design.md) | D | 南向连接池在等待者取消后继续释放连接的设计方案 | mingo007 | — |
| [D-20261230-1219-runtime-push-drain](designs/active/D-20261230-1219-runtime-push-drain/design.md) | D | Runtime 关停只等待推送准备和路由收尾 | mingo007 | — |
| [D-20261230-1257-managed-ws-retry-guard](designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) | D | 托管 WebSocket 按建连尝试校验重试资格 | mingo007 | — |
| [D-20261230-1308-websocket-handshake-retirement](designs/active/D-20261230-1308-websocket-handshake-retirement/design.md) | D | 南向 WebSocket 握手沿用原连接代次 | mingo007 | — |
| [D-20261230-1323-websocket-failure-owner](designs/active/D-20261230-1323-websocket-failure-owner/design.md) | D | 南向 WebSocket 收发故障按代次处理设计方案 | mingo007 | — |
| [F_20261223_1552_adx-websocket-connection](features/F_20261223_1552_adx-websocket-connection.md) | F | 一体机托管连接与南向编排解耦 | zhuyutong | 无独立 D：按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。 |
| [F_20261224_2005_managed-ws-attempt](features/F_20261224_2005_managed-ws-attempt.md) | F | 托管 WebSocket 建连结果与追踪归属一同登记和清理 | mingo007 | 无独立 D：只合并连接池内部同一次建连的两份登记，不改变南向接口、重试、复用或关闭规则。 |
| [F_20261225_1252_websocket-disconnect-callback-ownership](features/F_20261225_1252_websocket-disconnect-callback-ownership.md) | F | 南向 WebSocket 断连回调任务所有权 | mingo007 | 无独立 D：单组件内的生命周期归属修复，沿用现有断连通知契约，不涉及独立方案选择或跨模块装配，因此无需独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261228_2050_websocket-cancel-expiry](features/F_20261228_2050_websocket-cancel-expiry.md) | F | WebSocket 按请求 ID 持有取消标记的到期动作 | mingo007 | 无独立 D：仅整理南向数据面内部到期动作的归属，不调整协议、业务重试、超时或队列分发契约。 |
| [F_20261228_2328_websocket-push-order-wait](features/F_20261228_2328_websocket-push-order-wait.md) | F | WebSocket 同轮推送只等待前帧结束 | mingo007 | 无独立 D：在现有连接任务归属下修正排序等待，不改变线协议、排序键或退订策略。 |
| [F_20261230_1201_southbound-pool-retirement](features/F_20261230_1201_southbound-pool-retirement.md) | F | 南向连接池持有等待取消后尚未结束的释放批次 | mingo007 | [D-20261230-1155-southbound-pool-retirement](designs/active/D-20261230-1155-southbound-pool-retirement/design.md) |
| [F_20261230_1227_runtime-push-drain](features/F_20261230_1227_runtime-push-drain.md) | F | Runtime 订阅准备和流式续租按操作收尾 | mingo007 | [D-20261230-1219-runtime-push-drain](designs/active/D-20261230-1219-runtime-push-drain/design.md) |
| [F_20261230_1300_managed-ws-retry-guard](features/F_20261230_1300_managed-ws-retry-guard.md) | F | 托管连接池在冷启动重试前复查建连尝试 | mingo007 | [D-20261230-1257-managed-ws-retry-guard](designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) |
| [F_20261230_1312_websocket-handshake-retirement](features/F_20261230_1312_websocket-handshake-retirement.md) | F | 南向 WebSocket 按连接代次管理在途握手和失败清理 | mingo007 | [D-20261230-1308-websocket-handshake-retirement](designs/active/D-20261230-1308-websocket-handshake-retirement/design.md) |
| [F_20261230_1333_websocket-failure-owner](features/F_20261230_1333_websocket-failure-owner.md) | F | 南向 WebSocket 按连接代次处理收发故障 | mingo007 | [D-20261230-1323-websocket-failure-owner](designs/active/D-20261230-1323-websocket-failure-owner/design.md) |
| [B_20261209_1436_enterprise_export_download](bugfix/channel_manager/B_20261209_1436_enterprise_export_download.md) | B | 企业版资产导出下载 400/502，且 HTTP 北向仅企业版挂载 | whds5279 | 无独立 D：企业平面 download 按 token/url 分流，缺路由三元组改为 400，资产 HTTP 北向只在企业版挂载。 |
| [B_20261221_1122_team-catalog-quota-deleted-session](bugfix/southbound/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版团队目录态 team.list 被网关亲和号带入会话分支 | zmingh | 无独立 D：无独立 D，跨两仓定点修复；Worker 侧分发与生命周期守卫见 jiuwenswarm B_20261221_1122_team-catalog-quota-deleted-session。 |
| [B_20261226_1931_websocket-push-task-owner](bugfix/southbound/B_20261226_1931_websocket-push-task-owner.md) | B | WebSocket 退订时遗漏同轮推送任务 | mingo007 | 无独立 D：按现有 WebSocket 连接规约修复推送任务收尾，不改变接口、线协议或排序键。 |
| [B_20261226_1941_http-sse-cancellation-owner](bugfix/southbound/B_20261226_1941_http-sse-cancellation-owner.md) | B | HTTP 流重试后旧清理任务提前解除迟到帧过滤 | mingo007 | 无独立 D：仅修正 HTTP 连接内取消标记与到期清理的归属，沿用原有重试条件、两秒窗口和帧格式。 |
| [B_20261228_2050_websocket-cancel-expiry](bugfix/southbound/B_20261228_2050_websocket-cancel-expiry.md) | B | WebSocket 连续超时后旧清理任务误删下一轮取消标记 | mingo007 | 无独立 D：恢复连接内已有的两秒迟到帧过滤，不改变请求 ID 复用策略。 |
| [B_20261230_1201_southbound-pool-retirement](bugfix/southbound/B_20261230_1201_southbound-pool-retirement.md) | B | 南向断开等待者取消后再次停机漏关连接 | mingo007 | [D-20261230-1155-southbound-pool-retirement](designs/active/D-20261230-1155-southbound-pool-retirement/design.md) |
| [B_20261230_1227_runtime-push-drain](bugfix/southbound/B_20261230_1227_runtime-push-drain.md) | B | Runtime 关停等待整个流消费者且可能打断订阅回滚 | mingo007 | [D-20261230-1219-runtime-push-drain](designs/active/D-20261230-1219-runtime-push-drain/design.md) |
| [B_20261230_1300_managed-ws-retry-guard](bugfix/southbound/B_20261230_1300_managed-ws-retry-guard.md) | B | 托管 WebSocket 退役后仍向旧目标重试握手 | mingo007 | [D-20261230-1257-managed-ws-retry-guard](designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) |
| [B_20261230_1312_websocket-handshake-retirement](bugfix/southbound/B_20261230_1312_websocket-handshake-retirement.md) | B | 固定目标显式断开后旧握手仍能发出请求 | mingo007 | [D-20261230-1308-websocket-handshake-retirement](designs/active/D-20261230-1308-websocket-handshake-retirement/design.md) |
| [B_20261230_1329_websocket-callback-drain](bugfix/southbound/B_20261230_1329_websocket-callback-drain.md) | B | 断连通知已结束但登记未移除时网关退出忙等 | mingo007 | 无独立 D：落实已有断连通知等待契约，修正同一组件内的任务终态判断，无新增接口或方案变更。 |
| [B_20261230_1329_websocket-failure-owner](bugfix/southbound/B_20261230_1329_websocket-failure-owner.md) | B | WebSocket 旧连接迟到的收发错误中断新请求 | mingo007 | [D-20261230-1323-websocket-failure-owner](designs/active/D-20261230-1323-websocket-failure-owner/design.md) |
| [S_02_adx-managed-client](specs/southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |
| [S_04_websocket-connection](specs/southbound/S_04_websocket-connection.md) | S | 南向 WebSocket 连接规约 | mingo007 | — |
| [S_05_runtime-push-drain](specs/southbound/S_05_runtime-push-drain.md) | S | Runtime 推送订阅关停规约 | mingo007 | — |

<a id="module-southbound-orchestration"></a>

## southbound/orchestration

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261204-1625-agentos-instance-admission](designs/active/D-20261204-1625-agentos-instance-admission/design.md) | D | AgentOS 单节点实例上限生命周期准入设计方案 | ruiqiang2 | — |
| [F_20261204_1705_agentos-instance-admission](features/F_20261204_1705_agentos-instance-admission.md) | F | AgentOS 单节点实例生命周期准入 | ruiqiang2 | [D-20261204-1625-agentos-instance-admission](designs/active/D-20261204-1625-agentos-instance-admission/design.md) |
| [F_20261223_1552_adx-websocket-connection](features/F_20261223_1552_adx-websocket-connection.md) | F | 一体机托管连接与南向编排解耦 | zhuyutong | 无独立 D：按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。 |
| [F_20261224_1000_enterprise-static-websocket](features/F_20261224_1000_enterprise-static-websocket.md) | F | 企业版固定地址直连复用 Static 编排 | zhuyutong | 无独立 D：按 GitCode 议题 477 已确认的第二阶段计划实施，复用第一阶段的预处理函数，未另建独立设计。 |
| [F_20261224_1535_retire-websocket-client](features/F_20261224_1535_retire-websocket-client.md) | F | 退役 WebSocket 兼容客户端并明确南向发送契约 | zhuyutong | 无独立 D：沿用 GitCode 议题 477 已确认的第三阶段，未另建独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [B_20261218_1027_agent-image-not-found](bugfix/southbound/B_20261218_1027_agent-image-not-found.md) | B | 第三方 Agent 镜像缺失被标记为可重试 | zhuyutong | 无独立 D：修正创建前的错误分类，沿用现有运行时清理机制。 |
| [B_20261221_1734_afs-workspace-affinity](bugfix/southbound/B_20261221_1734_afs-workspace-affinity.md) | B | AFS 工作区软链接解析后 ADX 跳过归属查询 | linkuan | 无独立 D：按 Issue 464 恢复 ADX 已有的工作区路径约定。 |
| [S_01_agentos-instance-admission](specs/southbound/S_01_agentos-instance-admission.md) | S | AgentOS 实例创建准入规约 | ruiqiang2 | — |
| [S_02_adx-managed-client](specs/southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |
| [S_03_static-client](specs/southbound/S_03_static-client.md) | S | 固定目标 WebSocket 客户端规约 | zhuyutong | — |

<a id="module-southbound-orchestration-delegated"></a>

## southbound/orchestration/delegated

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-1219-runtime-push-drain](designs/active/D-20261230-1219-runtime-push-drain/design.md) | D | Runtime 关停只等待推送准备和路由收尾 | mingo007 | — |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261228_2254_runtime-affinity-owner](features/F_20261228_2254_runtime-affinity-owner.md) | F | Runtime 流保活按当前实例续期 | mingo007 | 无独立 D：仅在委托客户端内落实断开时回收保活的既有职责，不改消息、路由、重试和团队终态契约。 |
| [F_20261230_1227_runtime-push-drain](features/F_20261230_1227_runtime-push-drain.md) | F | Runtime 订阅准备和流式续租按操作收尾 | mingo007 | [D-20261230-1219-runtime-push-drain](designs/active/D-20261230-1219-runtime-push-drain/design.md) |
| [B_20261218_1725_ag-ui-claim-recovery](bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261228_2254_runtime-affinity-owner](bugfix/southbound/B_20261228_2254_runtime-affinity-owner.md) | B | 断开后缓冲的团队延迟帧重新启动 Runtime 保活 | mingo007 | 无独立 D：单模块修复已结束的保活引用仍能申请团队占用的问题，不改变 SSE 交付。 |
| [B_20261230_1227_runtime-push-drain](bugfix/southbound/B_20261230_1227_runtime-push-drain.md) | B | Runtime 关停等待整个流消费者且可能打断订阅回滚 | mingo007 | [D-20261230-1219-runtime-push-drain](designs/active/D-20261230-1219-runtime-push-drain/design.md) |
| [S_05_runtime-push-drain](specs/southbound/S_05_runtime-push-drain.md) | S | Runtime 推送订阅关停规约 | mingo007 | — |

<a id="module-southbound-orchestration-managed"></a>

## southbound/orchestration/managed

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) | D | 解除托管路由对北向渠道实现的依赖 | mingo007 | — |
| [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) | D | 托管客户端持有断开与最终关停任务 | mingo007 | — |
| [D-20261230-1257-managed-ws-retry-guard](designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) | D | 托管 WebSocket 按建连尝试校验重试资格 | mingo007 | — |
| [F_20261223_1552_adx-websocket-connection](features/F_20261223_1552_adx-websocket-connection.md) | F | 一体机托管连接与南向编排解耦 | zhuyutong | 无独立 D：按 GitCode 议题 477 的第一阶段讨论拆分托管连接和请求预处理，沿用现有数据面及接口，未另建独立设计。 |
| [F_20261225_1045_managed-router-channel-boundary](features/F_20261225_1045_managed-router-channel-boundary.md) | F | 应用层桥接渠道能力并解除托管路由反向依赖 | mingo007 | [D-20261225-1045-managed-router-channel-boundary](designs/active/D-20261225-1045-managed-router-channel-boundary/design.md) |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [F_20261230_1252_managed-client-shutdown](features/F_20261230_1252_managed-client-shutdown.md) | F | 托管客户端按阶段共享断开与最终关停 | mingo007 | [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) |
| [F_20261230_1300_managed-ws-retry-guard](features/F_20261230_1300_managed-ws-retry-guard.md) | F | 托管连接池在冷启动重试前复查建连尝试 | mingo007 | [D-20261230-1257-managed-ws-retry-guard](designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) |
| [B_20261230_1252_managed-client-shutdown](bugfix/southbound/B_20261230_1252_managed-client-shutdown.md) | B | 托管客户端关停等待被取消后遗留连接 | mingo007 | [D-20261230-1247-managed-client-shutdown](designs/active/D-20261230-1247-managed-client-shutdown/design.md) |
| [B_20261230_1300_managed-ws-retry-guard](bugfix/southbound/B_20261230_1300_managed-ws-retry-guard.md) | B | 托管 WebSocket 退役后仍向旧目标重试握手 | mingo007 | [D-20261230-1257-managed-ws-retry-guard](designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) |
| [S_02_adx-managed-client](specs/southbound/S_02_adx-managed-client.md) | S | 一体机 ADX 托管客户端规约 | zhuyutong | — |

<a id="module-southbound-orchestration-static"></a>

## southbound/orchestration/static

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261224_1000_enterprise-static-websocket](features/F_20261224_1000_enterprise-static-websocket.md) | F | 企业版固定地址直连复用 Static 编排 | zhuyutong | 无独立 D：按 GitCode 议题 477 已确认的第二阶段计划实施，复用第一阶段的预处理函数，未另建独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [S_03_static-client](specs/southbound/S_03_static-client.md) | S | 固定目标 WebSocket 客户端规约 | zhuyutong | — |

<a id="module-startup"></a>

## startup

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261224_1535_retire-websocket-client](features/F_20261224_1535_retire-websocket-client.md) | F | 退役 WebSocket 兼容客户端并明确南向发送契约 | zhuyutong | 无独立 D：沿用 GitCode 议题 477 已确认的第三阶段，未另建独立设计。 |
| [F_20261225_1631_southbound-readability](features/F_20261225_1631_southbound-readability.md) | F | 南向请求链路与客户端选择的可读性重构 | zhuyutong | 无独立 D：沿用 GitCode 议题 489 的分阶段方案，未另建独立设计。 |
| [B_20261222_1718_harmonyos-startup](bugfix/startup/B_20261222_1718_harmonyos-startup.md) | B | 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时 | zhuyutong | 无独立 D：修复 #471 的启动故障，沿用原有配置和锁标记格式。 |
| [S_01_harmonyos-compatibility](specs/common/S_01_harmonyos-compatibility.md) | S | Gateway 鸿蒙沙箱启动兼容性规约 | zhuyutong | — |

<a id="module-storage"></a>

## storage

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261218_1202_section-write-snapshot](features/F_20261218_1202_section-write-snapshot.md) | F | 配置段写入复用同一次读取的正文、主键和版本 | mingo007 | 无独立 D：配置仓储内部读写路径优化，并为无主键 YAML 替换补充存储层快照条件删除；无独立设计。 |
| [F_20261225_1311_storage-scheduled-awaitable-ownership](features/F_20261225_1311_storage-scheduled-awaitable-ownership.md) | F | 存储桥接调度任务所有权 | mingo007 | 无独立 D：单个共享桥接入口的引用生命周期修复，不改变线程模型、调用接口或持久化格式，因此无需独立设计。 |
| [S_01_async-bridge](specs/storage/S_01_async-bridge.md) | S | 同步存储调用桥接规约 | mingo007 | — |

<a id="module-storage-backends"></a>

## storage/backends

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261219_1726_yaml-write-snapshot](features/F_20261219_1726_yaml-write-snapshot.md) | F | 文件后端在单次写锁内复用 YAML 文档 | mingo007 | 无独立 D：仅调整文件后端持锁读写的内部数据传递，不改存储协议和文件格式。 |
| [F_20261222_1444_file-partition-scan](features/F_20261222_1444_file-partition-scan.md) | F | 文件后端逐分区扫描，减少分页和写前定位的内存占用 | mingo007 | 无独立 D：单模块内部优化，不改变存储协议、文件格式或写锁语义。 |
| [F_20261222_2124_json-map-lookup](features/F_20261222_2124_json-map-lookup.md) | F | 文件后端按 JSON 映射键缩小查询范围 | mingo007 | 无独立 D：仅减少文件后端只读查询的记录构造，不改存储接口、锁或文件格式。 |

<a id="module-storage-backends-db"></a>

## storage/backends/db

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261223_1819_db-list-column-readers](features/F_20261223_1819_db-list-column-readers.md) | F | 数据库列表读取按查询复用列信息和方言 | mingo007 | 无独立 D：仅优化 DB 后端一次列表查询内的行转换，保持存储契约、字段类型和写入逻辑。 |

<a id="module-storage_assembly"></a>

## storage_assembly

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) | D | AG-UI 跨副本续跑与 ThreadStore 共享持久化设计方案 | Yukuan Jia | — |
| [F_20261218_1455_ag-ui-shared-thread-store](features/F_20261218_1455_ag-ui-shared-thread-store.md) | F | AG-UI 共享线程存储与跨副本续跑 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261218_1725_ag-ui-claim-recovery](bugfix/ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-telemetry-py"></a>

## telemetry.py

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261221_2102_gateway-logging-rework](features/F_20261221_2102_gateway-logging-rework.md) | F | 网关日志 | hh0205 | 无独立 D：网关与 JiuwenSwarm 使用相同的服务日志目录和消息关联字段。 |

<a id="module-tests-unit_tests-extensions"></a>

## tests/unit_tests/extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261230-1936-workspace-link-fixtures](designs/active/D-20261230-1936-workspace-link-fixtures/design.md) | D | 托管工作区目录链接测试设计方案 | mingo007 | — |
| [F_20261230_1939_workspace-link-fixtures](features/F_20261230_1939_workspace-link-fixtures.md) | F | 托管工作区路由测试使用可验证的目录重定向 | mingo007 | [D-20261230-1936-workspace-link-fixtures](designs/active/D-20261230-1936-workspace-link-fixtures/design.md) |
| [B_20261230_1939_workspace-link-fixtures](bugfix/extensions/B_20261230_1939_workspace-link-fixtures.md) | B | Windows 缺少链接特权时工作区路由测试在准备阶段失败 | mingo007 | [D-20261230-1936-workspace-link-fixtures](designs/active/D-20261230-1936-workspace-link-fixtures/design.md) |

<a id="module-tests-unit_tests-gateway"></a>

## tests/unit_tests/gateway

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [F_20261221_1052_channel-mount-declarations](features/F_20261221_1052_channel-mount-declarations.md) | F | 统一启动期通道挂载模型 | d-0771 | 无独立 D：方案二（统一启动期通道挂载模型）实施记录；前置方案一（部署 profile 与 StartupContext）已随 MR !1191 合入 upstream/develop。无独立设计文档入库。 |

<a id="module-transport"></a>

## transport

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) | D | AgentOS 证书模式下 Gateway 北向明文监听退场方案 | gcw_3GcDk5mt | — |
| [F_20261218_2012_web_plaintext_compat](features/F_20261218_2012_web_plaintext_compat.md) | F | WebChannel 在同一端口兼容旧客户端 | zhuyutong | 无独立 D：沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。 |
| [B_20261228_1651_agentos_web_tls](bugfix/channel_manager/B_20261228_1651_agentos_web_tls.md) | B | AgentOS Web TLS 仍对外提供明文入口 | gcw_3GcDk5mt | [D-20261228-1631-agentos-northbound-tls](designs/active/D-20261228-1631-agentos-northbound-tls/design.md) |

<a id="module-unclassified"></a>

## 未分类

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [README](designs/README.md) | D | 设计资产 | 待确认 | — |
| [REGISTRY](designs/REGISTRY.md) | D | 历史设计编号台账（REGISTRY） | 待确认 | — |
