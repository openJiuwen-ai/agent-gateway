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
| [application](#module-application) |
| [auth](#module-auth) |
| [channel_manager](#module-channel_manager) |
| [channel_manager/im_platforms/dingtalk](#module-channel_manager-im_platforms-dingtalk) |
| [channel_manager/im_platforms/feishu](#module-channel_manager-im_platforms-feishu) |
| [channel_manager/im_platforms/wechat](#module-channel_manager-im_platforms-wechat) |
| [channel_manager/im_platforms/welink](#module-channel_manager-im_platforms-welink) |
| [channel_manager/im_platforms/xiaoyi](#module-channel_manager-im_platforms-xiaoyi) |
| [channel_manager/protocol/ag_ui](#module-channel_manager-protocol-ag_ui) |
| [channel_manager/web](#module-channel_manager-web) |
| [common](#module-common) |
| [config](#module-config) |
| [config/enterprise/tables](#module-config-enterprise-tables) |
| [config/user_preference](#module-config-user_preference) |
| [config_poll](#module-config_poll) |
| [cron](#module-cron) |
| [enterprise](#module-enterprise) |
| [enterprise/config/effective](#module-enterprise-config-effective) |
| [enterprise/config/manager_config](#module-enterprise-config-manager_config) |
| [enterprise/db](#module-enterprise-db) |
| [enterprise/user_plane_auth](#module-enterprise-user_plane_auth) |
| [extensions/adx](#module-extensions-adx) |
| [extensions/agentos](#module-extensions-agentos) |
| [extensions/agentos/agentos_router](#module-extensions-agentos-agentos_router) |
| [extensions/redis](#module-extensions-redis) |
| [extensions_v2](#module-extensions_v2) |
| [extensions_v2/management](#module-extensions_v2-management) |
| [extensions_v2/webui](#module-extensions_v2-webui) |
| [gateway_lock.py](#module-gateway_lock-py) |
| [health_check](#module-health_check) |
| [hooks](#module-hooks) |
| [message_handler](#module-message_handler) |
| [resources](#module-resources) |
| [routing](#module-routing) |
| [scripts](#module-scripts) |
| [southbound/control](#module-southbound-control) |
| [southbound/data](#module-southbound-data) |
| [southbound/orchestration](#module-southbound-orchestration) |
| [southbound/orchestration/delegated](#module-southbound-orchestration-delegated) |
| [southbound/orchestration/managed](#module-southbound-orchestration-managed) |
| [startup](#module-startup) |
| [storage_assembly](#module-storage_assembly) |
| [tests/unit_tests/extensions](#module-tests-unit_tests-extensions) |
| [transport](#module-transport) |

<a id="module-application"></a>

## application

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261226_1845_channel-start-state](application/B_20261226_1845_channel-start-state.md) | B | 可选渠道启动任务完成时运行记录仍显示运行中，或迟到回调覆盖停止状态 | mingo007 | 无独立 D：修正 application 内自监听渠道启动任务的状态写入时点，沿用现有生命周期状态、停机流程和异常通知。 |
| [B_20261228_1651_agentos_web_tls](channel_manager/B_20261228_1651_agentos_web_tls.md) | B | AgentOS Web TLS 仍对外提供明文入口 | gcw_3GcDk5mt | [D-20261228-1631-agentos-northbound-tls](../designs/active/D-20261228-1631-agentos-northbound-tls/design.md) |
| [B_20261228_2033_startup-tcp-probe](application/B_20261228_2033_startup-tcp-probe.md) | B | 首连探测占用事件循环使启动取消晚于握手 | mingo007 | 无独立 D：落实已有异步 I/O 规则，不改变首连策略。 |
| [B_20261228_2156_assembly-rollback-cancellation](application/B_20261228_2156_assembly-rollback-cancellation.md) | B | 扩展清理被取消截断服务装配回滚 | mingo007 | 无独立 D：恢复已有装配失败清理约束，未变更扩展协议。 |
| [B_20261229_0957_assembly-edition-isolation](application/B_20261229_0957_assembly-edition-isolation.md) | B | 应用装配测试把版本替身留在惰性导入的 Cron 工厂 | mingo007 | 无独立 D：只隔离一个测试的进程级输入，不改变版本判定、选库或对外行为。 |
| [B_20261229_1035_application-shutdown](application/B_20261229_1035_application-shutdown.md) | B | 停机异常中断后续清理并覆盖原错 | mingo007 | [D-20261229-1014-application-shutdown](../designs/active/D-20261229-1014-application-shutdown/design.md) |
| [B_20261229_1833_prewarm-stop-admission](application/B_20261229_1833_prewarm-stop-admission.md) | B | 渠道预热停止后仍能登记工作或继续周期同步 | mingo007 | 无独立 D：同一宿主内完善已确认的预热任务归属，沿用开关、启停顺序及南向请求契约。 |
| [B_20261229_2254_redis-service-lifetime](application/B_20261229_2254_redis-service-lifetime.md) | B | 企业服务图退出后仍保留 Redis 客户端和健康任务 | mingo007 | [D-20261229-2247-redis-service-lifetime](../designs/active/D-20261229-2247-redis-service-lifetime/design.md) |
| [B_20261230_0929_agentos-ssh-default-off](application/B_20261230_0929_agentos-ssh-default-off.md) | B | AgentOS 模板开启 SSH，省略开关时端口配置也会触发监听 | gcw_3GcDk5mt | 无独立 D：修正现有 SSH 布尔开关的模板和缺省行为，沿用原有渠道生命周期。 |
| [B_20261230_1352_persistent-output-io](channel_manager/B_20261230_1352_persistent-output-io.md) | B | 后台投递任务同步校验文件阻塞同一事件循环 | mingo007 | [D-20261230-1346-persistent-output-io](../designs/active/D-20261230-1346-persistent-output-io/design.md) |
| [B_20261231_0704_optional-import-join](application/B_20261231_0704_optional-import-join.md) | B | 可选渠道导入期间重复取消会提前放行配置清理 | mingo007 | 无独立 D：恢复私有导入函数等待线程结束的既有约定，不修改配置回滚或停机规约。 |
| [B_20261231_0854_web-start-rollback](application/B_20261231_0854_web-start-rollback.md) | B | Web 启动回滚中断后残留注册或丢失启动错误 | mingo007 | [D-20261229-1014-application-shutdown](../designs/active/D-20261229-1014-application-shutdown/design.md) |

<a id="module-auth"></a>

## auth

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1600_login-models-block-model-list](auth/B_20261218_1600_login-models-block-model-list.md) | B | 登录服务卡住时 models.list 整体超时 | zhangfuzhi | 无独立 D：无独立 D，方案由用户确认后直接实施；消费方改动见 jiuwenswarm 仓 B_20261218_1600_login-models-block-model-list。 |
| [B_20261222_1718_harmonyos-startup](startup/B_20261222_1718_harmonyos-startup.md) | B | 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时 | zhuyutong | 无独立 D：修复 #471 的启动故障，沿用原有配置和锁标记格式。 |
| [B_20261230_1744_auth-session-file-identity](auth/B_20261230_1744_auth-session-file-identity.md) | B | 同时间戳替换会话存档后读到旧登录态 | mingo007 | 无独立 D：恢复既定的跨进程会话可见性，不改变持久化数据形态或公开调用方式。 |

<a id="module-channel_manager"></a>

## channel_manager

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261208_2134_enterprise-models-catalog](channel_manager/B_20261208_2134_enterprise-models-catalog.md) | B | 企业版 web models.list 下发幽灵模型条目 | zmingh | 无独立 D：无独立 D，方案取舍浓缩于修复与遗留节；服务端另一半修复见 jiuwenswarm 仓 B_20261208_2127。 |
| [B_20261217_0823_duplicate-processing-status](message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261228_1651_agentos_web_tls](channel_manager/B_20261228_1651_agentos_web_tls.md) | B | AgentOS Web TLS 仍对外提供明文入口 | gcw_3GcDk5mt | [D-20261228-1631-agentos-northbound-tls](../designs/active/D-20261228-1631-agentos-northbound-tls/design.md) |
| [B_20261229_1847_channel-config-rollback](channel_manager/B_20261229_1847_channel-config-rollback.md) | B | 渠道保存失败覆盖并发成功的配置 | mingo007 | [D-20261229-1840-channel-config-rollback](../designs/active/D-20261229-1840-channel-config-rollback/design.md) |
| [B_20261229_2131_web-proxy-pump-drain](channel_manager/B_20261229_2131_web-proxy-pump-drain.md) | B | Web 代理隧道取消时转发任务仍占用连接 | mingo007 | 无独立 D：修复单个隧道的退出路径，落实已有双向转发终止约定。 |
| [B_20261230_1343_persistent-output-fixtures](channel_manager/B_20261230_1343_persistent-output-fixtures.md) | B | 会话附件测试因目录符号链接权限而中断 | mingo007 | 无独立 D：只修正本地文件测试的前置条件，不改变附件投递契约。 |
| [B_20261230_1352_persistent-output-io](channel_manager/B_20261230_1352_persistent-output-io.md) | B | 后台投递任务同步校验文件阻塞同一事件循环 | mingo007 | [D-20261230-1346-persistent-output-io](../designs/active/D-20261230-1346-persistent-output-io/design.md) |

<a id="module-channel_manager-im_platforms-dingtalk"></a>

## channel_manager/im_platforms/dingtalk

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261219_1541_dingtalk-file-delivery](channel_manager/B_20261219_1541_dingtalk-file-delivery.md) | B | 钉钉兜底文件复用原消息的投递上下文 | mingo007 | 无独立 D：在钉钉渠道内部恢复已有的兜底发送流程，沿用原有文件消息协议和上传开关。 |
| [B_20261230_1400_dingtalk-upload-io](channel_manager/B_20261230_1400_dingtalk-upload-io.md) | B | 钉钉文件上传阻塞事件循环并在等待 HTTP 时持有媒体文件 | mingo007 | [D-20261230-1357-dingtalk-upload-io](../designs/active/D-20261230-1357-dingtalk-upload-io/design.md) |
| [B_20261230_1409_dingtalk-callback-retirement](channel_manager/B_20261230_1409_dingtalk-callback-retirement.md) | B | 钉钉任务排空后旧 SDK 处理器仍能发起宿主投递 | mingo007 | [D-20261230-1406-dingtalk-callback-retirement](../designs/active/D-20261230-1406-dingtalk-callback-retirement/design.md) |

<a id="module-channel_manager-im_platforms-feishu"></a>

## channel_manager/im_platforms/feishu

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_2040_feishu-reply-ack](channel_manager/B_20261228_2040_feishu-reply-ack.md) | B | 飞书停止后仍有数字分身回执在运行，迟到的主回复还能追加回执 | mingo007 | 无独立 D：恢复单渠道 stop 清理后台任务的职责，不修改消息或共享协议。 |
| [B_20261230_1148_feishu-card-finalization](channel_manager/B_20261230_1148_feishu-card-finalization.md) | B | 飞书卡片写失败漏关及并发收尾重复请求 | mingo007 | [D-20261230-1139-feishu-card-finalization](../designs/active/D-20261230-1139-feishu-card-finalization/design.md) |
| [B_20261230_1451_feishu-upload-receipt](channel_manager/B_20261230_1451_feishu-upload-receipt.md) | B | 飞书图片回退上传后清理临时文件导致漏发 | mingo007 | [D-20261230-1442-feishu-upload-receipt](../designs/active/D-20261230-1442-feishu-upload-receipt/design.md) |

<a id="module-channel_manager-im_platforms-wechat"></a>

## channel_manager/im_platforms/wechat

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |

<a id="module-channel_manager-im_platforms-welink"></a>

## channel_manager/im_platforms/welink

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261231_0001_welink-live-fanout](channel_manager/B_20261231_0001_welink-live-fanout.md) | B | WeLink 分发群消息时仍调用热更新前的助手实例 | mingo007 | 无独立 D：恢复共享读取器对当前绑定和原待办身份的既有约束，不改变配置或存档。 |
| [B_20261231_0010_welink-reader-identity](channel_manager/B_20261231_0010_welink-reader-identity.md) | B | WeLink 轮询在 CLI 明确返回其他账号时仍读取历史和重放待办 | mingo007 | 无独立 D：轮询复用既有读账号约束，保留扫码流程、状态解析、缓存间隔和存档格式。 |

<a id="module-channel_manager-im_platforms-xiaoyi"></a>

## channel_manager/im_platforms/xiaoyi

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_1546_xiaoyi-processing-final](channel_manager/B_20261228_1546_xiaoyi-processing-final.md) | B | 小艺处理中快照提前关闭 A2A 任务 | zhongxiaotian | 无独立 D：复用现有整轮结束判定，局部纠正事件分类。 |
| [B_20261228_2117_xiaoyi-push-window-owner](channel_manager/B_20261228_2117_xiaoyi-push-window-owner.md) | B | 小艺团队推送在等待 webhook 时收到的新消息无人发送 | mingo007 | 无独立 D：沿用每用户一个推送任务的既有规则，修复任务提前退出与旧任务误清理。 |

<a id="module-channel_manager-protocol-ag_ui"></a>

## channel_manager/protocol/ag_ui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261207_2050_keepalive_before_acceptance](ag_ui/B_20261207_2050_keepalive_before_acceptance.md) | B | AG-UI 受理确认前心跳被误判为业务事件 | Yukuan Jia | 无独立 D：单模块协议流过滤缺陷修复，不改变 AG-UI 公共请求或事件契约。 |
| [B_20261218_1455_ag-ui-terminal-release](ag_ui/B_20261218_1455_ag-ui-terminal-release.md) | B | AG-UI 已发送终帧时下一轮仍可能遇到线程占用 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261218_1725_ag-ui-claim-recovery](ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-channel_manager-web"></a>

## channel_manager/web

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1401_standalone-enable-result](extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |
| [B_20261203_0953_execution-completion-marker](message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [B_20261207_1444_team-pause-stream-scope](message_handler/B_20261207_1444_team-pause-stream-scope.md) | B | 团队暂停被拒或回包迟到时误撤接收流 | Yoggaboomin | 无独立 D：按任务中已确认的修复方案落实，沿用现有暂停事件与协议。 |
| [B_20261208_0918_welink-bindings-edition-check-at-import](channel_manager/web/B_20261208_0918_welink-bindings-edition-check-at-import.md) | B | WeLink 本地接口在并行单测中偶发被判为企业版而拒绝 | yechenzhen | 无独立 D：单模块的测试隔离缺陷修复，WeLink 本地接口的企业版判定规则没有变化，无独立设计。 |
| [B_20261209_1436_enterprise_export_download](channel_manager/B_20261209_1436_enterprise_export_download.md) | B | 企业版资产导出下载 400/502，且 HTTP 北向仅企业版挂载 | whds5279 | 无独立 D：企业平面 download 按 token/url 分流，缺路由三元组改为 400，资产 HTTP 北向只在企业版挂载。 |
| [B_20261220_1321_session-delete-completion](channel_manager/web/B_20261220_1321_session-delete-completion.md) | B | 会话删除失败时保留上下文，完成快照先到时仍能释放 | mingo007 | 无独立 D：修正既有会话删除结果的判断和轮询时序，不改变 RPC 或事件格式。 |
| [B_20261224_1416_skill-metadata-status](channel_manager/web/B_20261224_1416_skill-metadata-status.md) | B | 技能元数据错误在 Web 导入时被映射为 HTTP 500 | zhangmeiliang | 无独立 D：沿用已有技能包输入错误的 HTTP 400 约定，保留 RPC 响应结构。 |
| [B_20261226_2005_websocket-probe-close](channel_manager/web/B_20261226_2005_websocket-probe-close.md) | B | 共享端口测试的 WebSocket 探针未发送关闭帧 | mingo007 | 无独立 D：仅修正本地监听测试替身的连接生命周期，不修改 Web 渠道和企业链路策略。 |
| [B_20261228_2218_git-watch-live-delivery](channel_manager/web/B_20261228_2218_git-watch-live-delivery.md) | B | Git 共享轮询在退订后仍向旧订阅推送 | mingo007 | 无独立 D：修正注册表内部对已清理订阅的使用，不改变 /ws/git 协议或轮询策略。 |
| [B_20261228_2225_git-watch-snapshot-sources](channel_manager/web/B_20261228_2225_git-watch-snapshot-sources.md) | B | 会话摘要覆盖工作区文件导致 Git 轮询推空并漏报 | mingo007 | 无独立 D：仅纠正轮询内部选取状态的来源，保留首次快照、失败降级和事件契约。 |
| [B_20261228_2243_web-test-runtime-isolation](channel_manager/web/B_20261228_2243_web-test-runtime-isolation.md) | B | 原生 Web 单测意外启动扩展与本机 CLI，影响 ping 与后续 WSS 停机 | mingo007 | 无独立 D：测试夹具限定原生协议场景，不改变通道启动或请求排空策略。 |
| [B_20261228_2302_git-watch-snapshot-order](channel_manager/web/B_20261228_2302_git-watch-snapshot-order.md) | B | Git 旧轮询覆盖切换后的首个文件快照 | mingo007 | 无独立 D：修复注册表内首响和共享轮询交错时错误发布数据的问题，沿用原协议和按层回滚语义。 |
| [B_20261228_2321_web-config-finite-numbers](channel_manager/web/B_20261228_2321_web-config-finite-numbers.md) | B | Web 配置转换接受非有限间隔或抛出溢出异常 | mingo007 | 无独立 D：修复现有 Web 配置入口的数值转换，不改变渠道业务规则。 |
| [B_20261229_2115_enterprise-sse-final-before-status](channel_manager/web/B_20261229_2115_enterprise-sse-final-before-status.md) | B | 企业版聊天 SSE 在停止状态早到时丢失 chat.final | hanjiahui | 无独立 D：按问题日志中已确认的 9263 修改方案修复企业版 HTTP SSE 收束顺序，不新增独立设计编号。 |
| [B_20261229_2309_web-cron-live-response](channel_manager/web/B_20261229_2309_web-cron-live-response.md) | B | Web Cron 直播发送中断后残留订阅和 Redis 桥接 | mingo007 | [D-20261229-2304-web-cron-live-response](../designs/active/D-20261229-2304-web-cron-live-response/design.md) |
| [B_20261230_0946_web-outbound-send-sync](channel_manager/web/B_20261230_0946_web-outbound-send-sync.md) | B | 出站隔离用例在快连接记录最终帧前误报丢帧 | mingo007 | 无独立 D：测试等待开始信号却断言完成状态，不涉及生产契约。 |
| [B_20261230_1002_web-registration-lifetime](channel_manager/web/B_20261230_1002_web-registration-lifetime.md) | B | Web 消息循环前中断遗留路由和写任务 | mingo007 | [D-20261230-0956-web-registration-lifetime](../designs/active/D-20261230-0956-web-registration-lifetime/design.md) |
| [B_20261230_1110_workspace-error-isolation](channel_manager/web/B_20261230_1110_workspace-error-isolation.md) | B | 工作区转发异常和取消会触发个人版宿主导入 | mingo007 | 无独立 D：修复单模块异常分支绕过现有版本和宿主能力判断的问题，不改变公开接口。 |
| [B_20261230_1931_web-registration-order](channel_manager/web/B_20261230_1931_web-registration-order.md) | B | 同一时钟刻度内的 Web 重连无法接收在途回复 | mingo007 | 无独立 D：修复连接注册顺序误判，不改变 Web 协议或消息归属。 |
| [B_20261230_2247_listener-extension-isolation](channel_manager/web/B_20261230_2247_listener-extension-isolation.md) | B | 共享端口测试首个连接在扩展冷启动时超时 | mingo007 | 无独立 D：只隔离本地监听测试不需要的扩展启动，不改企业鉴权、监听或扩展生命周期。 |
| [B_20261231_1135_web-file-picker](channel_manager/web/B_20261231_1135_web-file-picker.md) | B | 单文件选择器误开父目录且无法按扩展名筛选 | lizhiyuan | 无独立 D：修复现有本地单文件选择器，新增可选筛选参数，沿用原有返回格式，无独立设计文档。 |

<a id="module-common"></a>

## common

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261215_1553_parallel-swarmflow-round](cron/B_20261215_1553_parallel-swarmflow-round.md) | B | 同一轮并行运行的 SwarmFlow 工作流提前结束会话 | Yoggaboomin | 无独立 D：在已有轮次完成判定中区分并行工作流，沿用现有事件协议。 |
| [B_20261217_0823_duplicate-processing-status](message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261222_1718_harmonyos-startup](startup/B_20261222_1718_harmonyos-startup.md) | B | 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时 | zhuyutong | 无独立 D：修复 #471 的启动故障，沿用原有配置和锁标记格式。 |
| [B_20261228_2205_cli-control-drain](common/B_20261228_2205_cli-control-drain.md) | B | 本机管理关停等待连接导致排空超时失效 | mingo007 | 无独立 D：修复内部监听与连接清理顺序，保留现有宽限期和授权边界。 |
| [B_20261230_2002_shared-profile-fixtures](common/B_20261230_2002_shared-profile-fixtures.md) | B | Windows 默认临时目录中经共享 profile 联接建目录失败 | mingo007 | 无独立 D：只调整共享目录测试数据的准备顺序，不改变迁移、兼容链接或日志契约。 |

<a id="module-config"></a>

## config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_0912_cluster-identity-publication](config/B_20261230_0912_cluster-identity-publication.md) | B | 迟到的集群身份读取覆盖本机已完成的变更 | mingo007 | [D-20261230-0907-cluster-identity-publication](../designs/active/D-20261230-0907-cluster-identity-publication/design.md) |

<a id="module-config-enterprise-tables"></a>

## config/enterprise/tables

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261225_1743_team-quota-int32max](enterprise/B_20261225_1743_team-quota-int32max.md) | B | 团队配额三参数上限 1000 且 X/Y 无不限制表达 | zmingh | 无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。 |

<a id="module-config-user_preference"></a>

## config/user_preference

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_2109_preference-cache-fill](config/B_20261228_2109_preference-cache-fill.md) | B | 较早的语言查询在保存完成后把本机缓存改回旧值 | mingo007 | 无独立 D：复用现有缓存锁保护已保存的条目，不改变持久化和公开契约。 |

<a id="module-config_poll"></a>

## config_poll

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_0912_cluster-identity-publication](config/B_20261230_0912_cluster-identity-publication.md) | B | 迟到的集群身份读取覆盖本机已完成的变更 | mingo007 | [D-20261230-0907-cluster-identity-publication](../designs/active/D-20261230-0907-cluster-identity-publication/design.md) |

<a id="module-cron"></a>

## cron

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261204_1115_etcd_watch_reload_retry](cron/B_20261204_1115_etcd_watch_reload_retry.md) | B | 恢复 etcd 定时任务监听的重载重试 | Yoggaboomin | 无独立 D：恢复此前的监听重试行为，沿用 etcd 存储已有的退避机制。 |
| [B_20261204_1517_workspace_result_push_retry](cron/B_20261204_1517_workspace_result_push_retry.md) | B | workspace 归属查询失败后重试推送定时任务结果 | Yoggaboomin | 无独立 D：修复既有 workspace 归属过滤中的漏推，沿用当前调度队列，无独立设计。 |
| [B_20261215_1553_parallel-swarmflow-round](cron/B_20261215_1553_parallel-swarmflow-round.md) | B | 同一轮并行运行的 SwarmFlow 工作流提前结束会话 | Yoggaboomin | 无独立 D：在已有轮次完成判定中区分并行工作流，沿用现有事件协议。 |
| [B_20261219_1749_cron-redis-publisher](cron/B_20261219_1749_cron-redis-publisher.md) | B | 定时任务直播的 Redis 发布任务在排空后退出 | mingo007 | 无独立 D：仅调整进程内串行发布任务的生命周期，不改变订阅接口和 Redis 协议。 |
| [B_20261221_2130_cron-default-project-update](cron/B_20261221_2130_cron-default-project-update.md) | B | 默认项目下的定时任务编辑后无法保存 | zhuyutong | 无独立 D：修复默认项目回传时的校验错误，沿用既有接口和存储格式。 |
| [B_20261228_2146_cron-remote-replay-expiry](cron/B_20261228_2146_cron-remote-replay-expiry.md) | B | 只接收远端 Cron 直播帧的副本未回收去重记录 | mingo007 | 无独立 D：沿用既有空闲回放过期和订阅隔离规则，不改变帧格式与 Redis 协议。 |
| [B_20261229_1823_cron-cancel-notification](cron/B_20261229_1823_cron-cancel-notification.md) | B | Cron 取消时查询存储导致错误写回或重开连接 | mingo007 | 无独立 D：单个调度器内修正取消分类对可选通知的依赖，复用已有生命周期契约。 |
| [B_20261229_2300_cron-reload-cancel-sync](cron/B_20261229_2300_cron-reload-cancel-sync.md) | B | Cron 重载测试将远端取消已登记误判为已启动 | mingo007 | 无独立 D：仅修正既有测试时序，不改变重载或任务托管契约。 |
| [B_20261229_2315_cron-replay-ownership](cron/B_20261229_2315_cron-replay-ownership.md) | B | Cron 观看者退订后未结束的回放查询仍占用连接 | mingo007 | 无独立 D：总线内部回放任务的所有权修复，沿用当前队列隔离规则。 |

<a id="module-enterprise"></a>

## enterprise

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261225_1743_team-quota-int32max](enterprise/B_20261225_1743_team-quota-int32max.md) | B | 团队配额三参数上限 1000 且 X/Y 无不限制表达 | zmingh | 无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。 |

<a id="module-enterprise-config-effective"></a>

## enterprise/config/effective

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261219_1710_effective-config-lock-release](enterprise/B_20261219_1710_effective-config-lock-release.md) | B | 企业生效配置缓存的按键锁随最后一个使用者释放 | mingo007 | 无独立 D：沿用 #242 已确认的按键锁引用计数方案，在最新 develop 的缓存基类上合并为单一实现。 |

<a id="module-enterprise-config-manager_config"></a>

## enterprise/config/manager_config

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261225_1743_team-quota-int32max](enterprise/B_20261225_1743_team-quota-int32max.md) | B | 团队配额三参数上限 1000 且 X/Y 无不限制表达 | zmingh | 无独立 D：范围/归一/兼容方案与用户逐项确认后直接实施；manager 侧与用户面配套改动分别在 agent-runtime、jiuwenswarm 仓，见各仓 INDEX 备注。 |

<a id="module-enterprise-db"></a>

## enterprise/db

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261229_2344_team-store-startup-rollback](enterprise/db/B_20261229_2344_team-store-startup-rollback.md) | B | 团队共享库初始化失败后遗留工作线程和候选连接 | mingo007 | [D-20261229-2336-team-store-startup-rollback](../designs/active/D-20261229-2336-team-store-startup-rollback/design.md) |
| [B_20261229_2354_team-store-call-deadline](enterprise/db/B_20261229_2354_team-store-call-deadline.md) | B | 团队库已结束的超时查询误触发断开和重连 | mingo007 | [D-20261229-2350-team-store-call-deadline](../designs/active/D-20261229-2350-team-store-call-deadline/design.md) |
| [B_20261230_0002_team-store-reconnect-owner](enterprise/db/B_20261230_0002_team-store-reconnect-owner.md) | B | 共享团队库并发超时导致重复建连并遗留未接管连接 | mingo007 | [D-20261229-2359-team-store-reconnect-owner](../designs/active/D-20261229-2359-team-store-reconnect-owner/design.md) |

<a id="module-enterprise-user_plane_auth"></a>

## enterprise/user_plane_auth

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_1710_user-plane-no-organization-admission](enterprise/user_plane_auth/B_20261209_1710_user-plane-no-organization-admission.md) | B | 不属于任何组织的用户被 Gateway 的组织归属核对拒绝 | yechenzhen | [D-20261205-1646-enterprise-user-plane-auth](../designs/active/D-20261205-1646-enterprise-user-plane-auth/design.md) |
| [B_20261230_1051_user-plane-gate-close](enterprise/user_plane_auth/B_20261230_1051_user-plane-gate-close.md) | B | 身份中心关闭异常或停机取消后遗留 Manager 连接 | mingo007 | [D-20261230-1048-user-plane-gate-close](../designs/active/D-20261230-1048-user-plane-gate-close/design.md) |

<a id="module-extensions-adx"></a>

## extensions/adx

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_1252_managed-client-shutdown](southbound/B_20261230_1252_managed-client-shutdown.md) | B | 托管客户端关停等待被取消后遗留连接 | mingo007 | [D-20261230-1247-managed-client-shutdown](../designs/active/D-20261230-1247-managed-client-shutdown/design.md) |

<a id="module-extensions-agentos"></a>

## extensions/agentos

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1027_agent-image-not-found](southbound/B_20261218_1027_agent-image-not-found.md) | B | 第三方 Agent 镜像缺失被标记为可重试 | zhuyutong | 无独立 D：修正创建前的错误分类，沿用现有运行时清理机制。 |
| [B_20261229_1050_revocation-task-finalization](agentos/B_20261229_1050_revocation-task-finalization.md) | B | 吊销订阅任务收尾阻断 Python 3.14 严格导入 | mingo007 | [D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [B_20261229_1057_revocation-job-drain](agentos/B_20261229_1057_revocation-job-drain.md) | B | 吊销清理等待已完成任务时占住事件循环 | mingo007 | [D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [B_20261229_1435_revocation-round-isolation](agentos/B_20261229_1435_revocation-round-isolation.md) | B | 吊销订阅旧轮回调迟到后继续处理过期记录 | mingo007 | [D-20261229-1429-revocation-round-isolation](../designs/active/D-20261229-1429-revocation-round-isolation/design.md) |
| [B_20261229_1442_revocation-reconnect-step](agentos/B_20261229_1442_revocation-reconnect-step.md) | B | AgentOS 吊销订阅就绪后断流误选末档重连间隔 | mingo007 | [D-20261210-1341-agentos-auth-revocation](../designs/active/D-20261210-1341-agentos-auth-revocation/design.md) |
| [B_20261229_1810_revocation-store-lifecycle](agentos/B_20261229_1810_revocation-store-lifecycle.md) | B | AgentOS 吊销订阅停止后快照客户端未关闭 | mingo007 | [D-20261229-1759-revocation-store-lifecycle](../designs/active/D-20261229-1759-revocation-store-lifecycle/design.md) |

<a id="module-extensions-agentos-agentos_router"></a>

## extensions/agentos/agentos_router

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_1242_agentos-iam-transport-close](agentos/B_20261230_1242_agentos-iam-transport-close.md) | B | AgentOS 扩展正常关停遗留 IAM 长连接 | mingo007 | [D-20261230-1236-agentos-iam-transport-close](../designs/active/D-20261230-1236-agentos-iam-transport-close/design.md) |
| [B_20261230_1252_managed-client-shutdown](southbound/B_20261230_1252_managed-client-shutdown.md) | B | 托管客户端关停等待被取消后遗留连接 | mingo007 | [D-20261230-1247-managed-client-shutdown](../designs/active/D-20261230-1247-managed-client-shutdown/design.md) |

<a id="module-extensions-redis"></a>

## extensions/redis

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261229_2243_redis-subscription-lifetime](extensions/B_20261229_2243_redis-subscription-lifetime.md) | B | 订阅或退订中断后 Redis 连接未归还 | mingo007 | 无独立 D：在内置客户端内修正已有订阅资源的释放边界，不修改 Redis 或实时流契约。 |
| [B_20261229_2254_redis-service-lifetime](application/B_20261229_2254_redis-service-lifetime.md) | B | 企业服务图退出后仍保留 Redis 客户端和健康任务 | mingo007 | [D-20261229-2247-redis-service-lifetime](../designs/active/D-20261229-2247-redis-service-lifetime/design.md) |

<a id="module-extensions_v2"></a>

## extensions_v2

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261202_1401_standalone-enable-result](extensions_v2/B_20261202_1401_standalone-enable-result.md) | B | 独立 Gateway 扩展重新启用的加载回执 | Song Haoran | 无独立 D：修复既有启用操作的回执与实际激活语义。 |
| [B_20261221_1623_theme-surface-slots](extensions_v2/B_20261221_1623_theme-surface-slots.md) | B | 外观包无法设置侧栏、悬停和对话气泡的颜色 | Song Haoran | 无独立 D：在 S_08 已有的 tokens 白名单上增加变量，配色部件与快照格式不变；产品取舍记录在本文。 |
| [B_20261223_1725_popup-surface-slot](extensions_v2/B_20261223_1725_popup-surface-slot.md) | B | 外观包无法设置弹出层的颜色 | Song Haoran | 无独立 D：在 S_08 已有的 tokens 白名单上增加一个变量，配色部件与快照格式不变。 |
| [B_20261228_1214_bundle-member-switches](extensions_v2/B_20261228_1214_bundle-member-switches.md) | B | 组合包重新启用时 Gateway 成员未恢复 | lizhiyuan | 无独立 D：沿用 S_01 的安装记录和运行报告约定，修正释放实例时对成员开关的写入。 |
| [B_20261228_1215_presentation-ready](extensions_v2/B_20261228_1215_presentation-ready.md) | B | 没有应用形态插件时页面就绪通知被误转发 | lizhiyuan | 无独立 D：沿用 S_11 的槽位归属和 WebUI 既有回执，不新增协议。 |
| [B_20261228_2133_extension-install-rollback](extensions_v2/B_20261228_2133_extension-install-rollback.md) | B | 扩展初始化中断后遗留运行时或包存储绑定 | mingo007 | 无独立 D：修复既有装配失败降级与单例释放流程，不改公开接口。 |
| [B_20261228_2139_cli-install-forwarding](extensions_v2/B_20261228_2139_cli-install-forwarding.md) | B | 本机 CLI 安装处理器取消后转发任务仍在运行 | mingo007 | 无独立 D：落实 S_01 已有的组合包转发任务清理规则，不改安装协议。 |
| [B_20261229_2145_extension-shutdown-drain](extensions_v2/B_20261229_2145_extension-shutdown-drain.md) | B | 关闭本机 CLI 失败或停机被取消后丢失扩展运行时 | mingo007 | [D-20261229-2144-extension-shutdown-drain](../designs/active/D-20261229-2144-extension-shutdown-drain/design.md) |
| [B_20261229_2158_extension-build-lifetime](extensions_v2/B_20261229_2158_extension-build-lifetime.md) | B | 正常停机误注销冻结处理器，注册中断却漏回滚 | mingo007 | [D-20261229-2156-extension-build-lifetime](../designs/active/D-20261229-2156-extension-build-lifetime/design.md) |
| [B_20261229_2217_extension-symlink-fixtures](extensions_v2/B_20261229_2217_extension-symlink-fixtures.md) | B | Windows 无创建链接权限时扩展测试未到达业务断言 | mingo007 | 无独立 D：单个测试目录的环境依赖隔离，不修改扩展运行时。 |
| [B_20261229_2228_extension-member-sync-stop](extensions_v2/B_20261229_2228_extension-member-sync-stop.md) | B | 在途成员同步在运行时关闭后重新创建重试 | mingo007 | [D-20261229-2223-extension-member-sync-stop](../designs/active/D-20261229-2223-extension-member-sync-stop/design.md) |
| [B_20261230_1057_browser-bridge-test-data](extensions_v2/B_20261230_1057_browser-bridge-test-data.md) | B | 浏览器桥单测向工作目录的宿主外观记录追加测试包 | mingo007 | 无独立 D：单个测试模块漏传已有数据目录参数，不改变运行时契约。 |

<a id="module-extensions_v2-management"></a>

## extensions_v2/management

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261229_2235_extension-conflict-retry-stop](extensions_v2/B_20261229_2235_extension-conflict-retry-stop.md) | B | 冲突重试在处理器释放后仍可刷新共享诊断 | mingo007 | 无独立 D：修正同一管理器的后台任务关闭时点，不新增跨宿主契约。 |

<a id="module-extensions_v2-webui"></a>

## extensions_v2/webui

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261229_2208_upload-preparation-owner](extensions_v2/B_20261229_2208_upload-preparation-owner.md) | B | 上传准备与后台撤销重复删除同一目录 | mingo007 | 无独立 D：落实 S_10 第 6 节既有错误码、并发限额与目录清理职责，单模块修复。 |

<a id="module-gateway_lock-py"></a>

## gateway_lock.py

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_2023_windows-holder-probe](startup/B_20261230_2023_windows-holder-probe.md) | B | Windows 进程查询失败时漏报存活的工作区锁持有者 | mingo007 | 无独立 D：仅修复 Windows 上已有持锁诊断的进程检查，系统锁与标记契约不变。 |

<a id="module-health_check"></a>

## health_check

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_2314_health-check-lifecycle](health_check/B_20261228_2314_health-check-lifecycle.md) | B | 探活热更新与启停交错后丢失任务句柄 | mingo007 | 无独立 D：修复探活服务实例内部的任务归属和配置切换时序。 |

<a id="module-hooks"></a>

## hooks

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261217_2215_hook-command-injection](hooks/B_20261217_2215_hook-command-injection.md) | B | Hook command 配置命令注入修复记录 | zhangzj | 无独立 D：明确的安全缺陷修复，无独立设计文档。 |

<a id="module-message_handler"></a>

## message_handler

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261203_0953_execution-completion-marker](message_handler/B_20261203_0953_execution-completion-marker.md) | B | 携带执行标识的结束标记被发布为空 chat.final | 刘瑜 | 无独立 D：补齐既有内部结束标记的执行标识兼容，不新增事件或改变业务事件语义。 |
| [B_20261207_1444_team-pause-stream-scope](message_handler/B_20261207_1444_team-pause-stream-scope.md) | B | 团队暂停被拒或回包迟到时误撤接收流 | Yoggaboomin | 无独立 D：按任务中已确认的修复方案落实，沿用现有暂停事件与协议。 |
| [B_20261217_0823_duplicate-processing-status](message_handler/B_20261217_0823_duplicate-processing-status.md) | B | 飞书单轮出现重复「处理中 / 已完成」状态消息 | liangfuqi | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261220_1152_persistent-round-terminal](message_handler/B_20261220_1152_persistent-round-terminal.md) | B | 持久团队流第二轮结束状态被上一轮去重记录拦截 | wangxiaolong100 | [D-20261217-0115-processing-status-dedup](../designs/proposals/D-20261217-0115-processing-status-dedup/design.md) |
| [B_20261228_2058_message-stream-consumer-close](message_handler/B_20261228_2058_message-stream-consumer-close.md) | B | 消息发布中断后南向流仍停在上一帧 | mingo007 | 无独立 D：仅补齐已有后台消费者的流释放，不改变消息格式、取消协议或会话终态规则。 |
| [B_20261229_2115_enterprise-sse-final-before-status](channel_manager/web/B_20261229_2115_enterprise-sse-final-before-status.md) | B | 企业版聊天 SSE 在停止状态早到时丢失 chat.final | hanjiahui | 无独立 D：按问题日志中已确认的 9263 修改方案修复企业版 HTTP SSE 收束顺序，不新增独立设计编号。 |
| [B_20261230_1829_inline-text-bytes](message_handler/B_20261230_1829_inline-text-bytes.md) | B | Windows 文本写入重复转换内联附件测试的 CRLF | mingo007 | 无独立 D：仅固定测试输入字节，不修改附件读取和转发契约。 |

<a id="module-resources"></a>

## resources

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_0929_agentos-ssh-default-off](application/B_20261230_0929_agentos-ssh-default-off.md) | B | AgentOS 模板开启 SSH，省略开关时端口配置也会触发监听 | gcw_3GcDk5mt | 无独立 D：修正现有 SSH 布尔开关的模板和缺省行为，沿用原有渠道生命周期。 |

<a id="module-routing"></a>

## routing

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1725_ag-ui-claim-recovery](ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261230_1017_ws-writer-drain-lifetime](routing/B_20261230_1017_ws-writer-drain-lifetime.md) | B | WebSocket 排空期间中断遗留队列或误取消注销 | mingo007 | [D-20261230-1010-ws-writer-drain-lifetime](../designs/active/D-20261230-1010-ws-writer-drain-lifetime/design.md) |

<a id="module-scripts"></a>

## scripts

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_1101_import-guard-source-encoding](scripts/B_20261230_1101_import-guard-source-encoding.md) | B | UTF-8 BOM 误报让反向依赖守卫看不到文件内的导入 | mingo007 | 无独立 D：修正单个工具对合法 Python 源文件的解析，不扩展允许的依赖或基线。 |

<a id="module-southbound-control"></a>

## southbound/control

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1725_ag-ui-claim-recovery](ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-southbound-data"></a>

## southbound/data

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261209_1436_enterprise_export_download](channel_manager/B_20261209_1436_enterprise_export_download.md) | B | 企业版资产导出下载 400/502，且 HTTP 北向仅企业版挂载 | whds5279 | 无独立 D：企业平面 download 按 token/url 分流，缺路由三元组改为 400，资产 HTTP 北向只在企业版挂载。 |
| [B_20261221_1122_team-catalog-quota-deleted-session](southbound/B_20261221_1122_team-catalog-quota-deleted-session.md) | B | 企业版团队目录态 team.list 被网关亲和号带入会话分支 | zmingh | 无独立 D：无独立 D，跨两仓定点修复；Worker 侧分发与生命周期守卫见 jiuwenswarm B_20261221_1122_team-catalog-quota-deleted-session。 |
| [B_20261226_1931_websocket-push-task-owner](southbound/B_20261226_1931_websocket-push-task-owner.md) | B | WebSocket 退订时遗漏同轮推送任务 | mingo007 | 无独立 D：按现有 WebSocket 连接规约修复推送任务收尾，不改变接口、线协议或排序键。 |
| [B_20261226_1941_http-sse-cancellation-owner](southbound/B_20261226_1941_http-sse-cancellation-owner.md) | B | HTTP 流重试后旧清理任务提前解除迟到帧过滤 | mingo007 | 无独立 D：仅修正 HTTP 连接内取消标记与到期清理的归属，沿用原有重试条件、两秒窗口和帧格式。 |
| [B_20261228_2050_websocket-cancel-expiry](southbound/B_20261228_2050_websocket-cancel-expiry.md) | B | WebSocket 连续超时后旧清理任务误删下一轮取消标记 | mingo007 | 无独立 D：恢复连接内已有的两秒迟到帧过滤，不改变请求 ID 复用策略。 |
| [B_20261230_1201_southbound-pool-retirement](southbound/B_20261230_1201_southbound-pool-retirement.md) | B | 南向断开等待者取消后再次停机漏关连接 | mingo007 | [D-20261230-1155-southbound-pool-retirement](../designs/active/D-20261230-1155-southbound-pool-retirement/design.md) |
| [B_20261230_1227_runtime-push-drain](southbound/B_20261230_1227_runtime-push-drain.md) | B | Runtime 关停等待整个流消费者且可能打断订阅回滚 | mingo007 | [D-20261230-1219-runtime-push-drain](../designs/active/D-20261230-1219-runtime-push-drain/design.md) |
| [B_20261230_1300_managed-ws-retry-guard](southbound/B_20261230_1300_managed-ws-retry-guard.md) | B | 托管 WebSocket 退役后仍向旧目标重试握手 | mingo007 | [D-20261230-1257-managed-ws-retry-guard](../designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) |
| [B_20261230_1312_websocket-handshake-retirement](southbound/B_20261230_1312_websocket-handshake-retirement.md) | B | 固定目标显式断开后旧握手仍能发出请求 | mingo007 | [D-20261230-1308-websocket-handshake-retirement](../designs/active/D-20261230-1308-websocket-handshake-retirement/design.md) |
| [B_20261230_1329_websocket-callback-drain](southbound/B_20261230_1329_websocket-callback-drain.md) | B | 断连通知已结束但登记未移除时网关退出忙等 | mingo007 | 无独立 D：落实已有断连通知等待契约，修正同一组件内的任务终态判断，无新增接口或方案变更。 |
| [B_20261230_1329_websocket-failure-owner](southbound/B_20261230_1329_websocket-failure-owner.md) | B | WebSocket 旧连接迟到的收发错误中断新请求 | mingo007 | [D-20261230-1323-websocket-failure-owner](../designs/active/D-20261230-1323-websocket-failure-owner/design.md) |

<a id="module-southbound-orchestration"></a>

## southbound/orchestration

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1027_agent-image-not-found](southbound/B_20261218_1027_agent-image-not-found.md) | B | 第三方 Agent 镜像缺失被标记为可重试 | zhuyutong | 无独立 D：修正创建前的错误分类，沿用现有运行时清理机制。 |
| [B_20261221_1734_afs-workspace-affinity](southbound/B_20261221_1734_afs-workspace-affinity.md) | B | AFS 工作区软链接解析后 ADX 跳过归属查询 | linkuan | 无独立 D：按 Issue 464 恢复 ADX 已有的工作区路径约定。 |

<a id="module-southbound-orchestration-delegated"></a>

## southbound/orchestration/delegated

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1725_ag-ui-claim-recovery](ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |
| [B_20261228_2254_runtime-affinity-owner](southbound/B_20261228_2254_runtime-affinity-owner.md) | B | 断开后缓冲的团队延迟帧重新启动 Runtime 保活 | mingo007 | 无独立 D：单模块修复已结束的保活引用仍能申请团队占用的问题，不改变 SSE 交付。 |
| [B_20261230_1227_runtime-push-drain](southbound/B_20261230_1227_runtime-push-drain.md) | B | Runtime 关停等待整个流消费者且可能打断订阅回滚 | mingo007 | [D-20261230-1219-runtime-push-drain](../designs/active/D-20261230-1219-runtime-push-drain/design.md) |

<a id="module-southbound-orchestration-managed"></a>

## southbound/orchestration/managed

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_1252_managed-client-shutdown](southbound/B_20261230_1252_managed-client-shutdown.md) | B | 托管客户端关停等待被取消后遗留连接 | mingo007 | [D-20261230-1247-managed-client-shutdown](../designs/active/D-20261230-1247-managed-client-shutdown/design.md) |
| [B_20261230_1300_managed-ws-retry-guard](southbound/B_20261230_1300_managed-ws-retry-guard.md) | B | 托管 WebSocket 退役后仍向旧目标重试握手 | mingo007 | [D-20261230-1257-managed-ws-retry-guard](../designs/active/D-20261230-1257-managed-ws-retry-guard/design.md) |

<a id="module-startup"></a>

## startup

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261222_1718_harmonyos-startup](startup/B_20261222_1718_harmonyos-startup.md) | B | 鸿蒙沙箱中 Gateway 配置初始化失败和单实例锁超时 | zhuyutong | 无独立 D：修复 #471 的启动故障，沿用原有配置和锁标记格式。 |

<a id="module-storage_assembly"></a>

## storage_assembly

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261218_1725_ag-ui-claim-recovery](ag_ui/B_20261218_1725_ag-ui-claim-recovery.md) | B | AG-UI 未派发请求的占用恢复与主备选库 | Yukuan Jia | [D-20261218-1209-ag-ui-shared-thread-store](../designs/active/D-20261218-1209-ag-ui-shared-thread-store/design.md) |

<a id="module-tests-unit_tests-extensions"></a>

## tests/unit_tests/extensions

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261230_1939_workspace-link-fixtures](extensions/B_20261230_1939_workspace-link-fixtures.md) | B | Windows 缺少链接特权时工作区路由测试在准备阶段失败 | mingo007 | [D-20261230-1936-workspace-link-fixtures](../designs/active/D-20261230-1936-workspace-link-fixtures/design.md) |

<a id="module-transport"></a>

## transport

| ID / 文档 | 类型 | 标题 | 作者 | 关联 D |
|---|---|---|---|---|
| [B_20261228_1651_agentos_web_tls](channel_manager/B_20261228_1651_agentos_web_tls.md) | B | AgentOS Web TLS 仍对外提供明文入口 | gcw_3GcDk5mt | [D-20261228-1631-agentos-northbound-tls](../designs/active/D-20261228-1631-agentos-northbound-tls/design.md) |
