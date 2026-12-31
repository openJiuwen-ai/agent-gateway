# Gateway 单进程重构边界

PR #108 将 `a8f694a7fb8c1b60438bdbdc5807bd3d14cb63f6` 重建到 develop
`7712e35ed0f65ceaadb6b03beaba91c1c4282502`。默认仍为单进程，不启用 Worker 池、
Control/Acceptor、IPC、fd 交接、用户亲和或 Cron 分片，不改变 HTTP 连接策略与配置持久化格式。

## P0/P1：启动与进程生命周期

`startup/bootstrap.py` 提供显式的环境、第三方日志、Gateway 日志与工作区准备阶段。
导入 helper 不执行这些阶段；入口仍按原顺序调用。父进程设置的
`AGENT_GATEWAY_RUNTIME_WORKSPACE_READY` 继续跳过重复准备，不恢复已删除的媒体能力迁移。

`startup/lifecycle.py` 保留原工作区 OS 锁：重复实例以状态码 1 退出，正常和异常退出释放锁。
SIGINT/SIGTERM 设置同一个退出事件，恢复已安装的信号处理器并等待遥测清理，包括部分信号
安装失败的路径。监督进程重启码 75 与无监督进程重启语义不变。日志保留默认路径、母仓
handler 复用、脱敏和级别更新；显式日志目录不能静默回退或在初始化后切换。

测试位于 `tests/unit_tests/gateway/` 下的 `test_startup_bootstrap.py`、
`test_startup_lifecycle.py`、`test_logging_directory.py`、
`test_gateway_main_contract.py` 和 `test_gateway_shutdown_contract.py`。

## P2-A：监听生命周期

`transport/uvicorn_listener.py` 拥有 Web HTTP/WebSocket 框架服务，
`transport/websocket_listener.py` 拥有 TUI/ACP 监听资源。构造不绑定端口，启动等待真正 ready，
停止等待完整关闭；关闭后的句柄不能重启。适配器不接管进程信号。

WebChannel 仍构建原 FastAPI 应用并拥有业务状态及清理，`start()` 仍长期运行；协议监听的
start 在绑定后返回。装配通过 `WebChannel.wait_ready()` 使用原五秒就绪边界，取消辅助
等待者不取消业务 owner。启动失败不能发布假 ready；关闭码 1001、带保护的 HTTP/WebSocket
协议与压缩默认值保持不变。

WebSocket 监听任务被取消时先关闭已绑定资源，原任务仍保持取消状态；其他等待者收到带原始
原因、可由 `except Exception` 捕获的 `RuntimeError`，不会被无关的 `CancelledError` 取消。
只有 ready 前的普通异常计为启动失败；ready 后的故障由 `wait_closed()` 报告，不改写已成功的
启动结果。已关闭的句柄仍拒绝再次 `start()`。

测试包括 `test_uvicorn_listener.py`、`test_websocket_listener.py`、
`test_gateway_listener_lifecycle.py` 及对应进程 ST，覆盖归档、活连接、取消、绑定失败和端口复用。

## P2-B：协议运行时

`routing/protocol_runtime.py` 拥有 ProtocolRuntime、ProtocolRuntimeConfig、RouteConfig、
ACP bridge 及请求、会话和连接索引。`app_gateway` 与 `routing.gateway_server` 的
GatewayServer、GatewayServerConfig 兼容导出仍是同一类对象的别名。

保留最新 develop 的 TUI 请求关联、会话切换、断线宽限、重连与路由隔离。客户端请求 ID 映射为
唯一内部上游 ID，响应时恢复；旧连接的迟到结果不能投递到替代窗口。新模块和测试使用当前
`e2a` 包，不使用旧 `openjiuwen_protocol` 路径。冷导入不初始化旧入口或提前加载 ACP。

测试包括 `test_protocol_runtime_import_contract.py`、`test_tui_request_correlation.py`、
`test_tui_lifecycle_routing.py` 与原 `test_app_gateway_acp.py` 兼容测试。

## P2-C：单进程装配

`app_gateway._run()` 将配置保存工厂、重启动作、预处理、连接及启动计时依赖显式传给
`application/single.py`。

- `services.py` 创建同一份 client、MessageHandler、ChannelManager 和公共服务，保留扩展
  选择、企业存储初始化与清理、provider 绑定及 AgentOS 配置轮询服务。
- `services.py` 为飞书和钉钉持久投递注入异步附件解析器。内置解析器在工作线程校验本地文件，
  ChannelManager 等待校验成功后再匹配当前渠道。已有平台文件键的投递不读取本地文件。
- client 选择保持当前 agent-client 模式校验与扩展客户端直连语义；文件型 Cron 迁移使用
  AgentServer 模型目录，不回退本地目录。
- `web.py` 装配原 WebChannel、handler、插件、Git watcher、推荐回调和首次请求门闩，不绑定监听。
- `tui_acp.py` 在 Web ready 后创建 TuiChannel、ACP 队列与唯一 ProtocolRuntime，通道注册后才订阅 client。
- `inbound.py`、`connection.py`、`configuration.py` 保留预处理、重试/就绪和配置 helper；
  旧导入兼容，patch 私有变量时应指向实际定义模块。
- 入站预处理保留 `app_id` 与当前 Web 本地方法路由：强制转发优先，已注册本地 handler
  留在本地，拒绝前缀不外发，未知 Web 方法默认仍可透传。
  `/acp` 复用同一套判定：拒绝前缀回 `METHOD_NOT_ALLOWED`，未登记方法按原方法名透传，
  其余方法（含已登记转发）先过企业版禁写判定，未登记方法再按原方法名透传；
  `/tui` 复用同一套判定；未登记方法默认按原方法名透传，严格模式开关可恢复白名单。
- `single.py` 在 dispatch/Cron 前启动 Web，保留配置轮询启停顺序和 TUI/ACP 装配前的原让步阶段。
  Web 就绪预算默认与进程冷启动预算一致，可用 `GATEWAY_WEB_READY_TIMEOUT_SECONDS` 覆盖。
  `0` 表示不等待，仅已经 ready 的监听可以通过检查。

抽取后，私有 monkeypatch 目标应指向实际定义模块：

| 旧 `app_gateway` 目标 | 新目标 |
| --- | --- |
| `configure_gateway_telemetry` | `agent_gateway.application.services.configure_gateway_telemetry` |
| `_agent_prewarm_enabled` / `_AGENT_PREWARM_EXCLUDED_CHANNELS` | `agent_gateway.application.single` |
| `_stop_web_runtime` / `_wait_for_web_channel_listening` | `agent_gateway.application.connection` |
| `_build_acp_route_binding` / `_build_route_config_map` | `agent_gateway.application.tui_acp` |
| 入站预处理 helper | `agent_gateway.application.inbound` |

运维检索日志时，TUI/ACP 后台任务名为 `tui-acp-protocol-runtime`。

可选渠道先于单进程装配抽取：先由旧入口完整调用，本阶段再将相同调用迁至 single。装配测试位于
`test_application_assembly_contract.py`，真实进程停启/锁测试位于
`st_test/testcases_gateway/test_gateway_single_lifecycle.py`。
正常退出可清理不意味着任意早期启动失败都具备事务式清理。

`assemble_services` 返回后，`run_single` 负责依次停止配置更新、渠道配置、预热、A2A、
协议、Web 和其他渠道，最后停止服务图并关闭遥测。`GatewayServices.stop` 维护图内顺序。
两层都会在某一步报错后继续尝试其余步骤。停机期间取消调用者不会中断本轮清理；
清理结束后优先保留启动或运行原错，其次传播停机取消，最后才是首个未容忍的清理错误。
各组件仍使用自己的超时，没有新增全局停机时限。

协议等待任务在重启决定时已有的失败不会重复否决重启。新的关键清理错误、停机取消或
执行重启前已设置的退出事件会阻止重启。见 `test_application_shutdown.py`。

## P2-D：可选渠道生命周期

`application/optional_channels.py::OptionalChannels` 拥有 IM、SSH、A2A、Web Proxy 配置、
实例和任务。host 显式传入依赖，保留 SDK 延迟导入、单渠道失败隔离及 revision 感知重试。
退出分三段：配置/重试任务、A2A、TUI/Web 后的其他渠道；等待后台取消任务结束。
`WebChannel.stop` 仍负责 Web Proxy 清理。

`ChannelManager` 在通知渠道回调前发布配置。回调报错时只撤销该次写入，保留其他渠道和同渠道
后续成功写入的配置。启动或重试提交的局部快照同样受保护。版本号记录写入尝试，不随回滚递减。
该保证只适用于内存配置，不补偿已执行的渠道启停或持久化操作。

钉钉渠道在停止时先关闭本轮 SDK 回调入口，再取消已登记的消息任务并关闭依赖。
旧处理器收到的消息、迟到的附件结果及订阅的群事件返回系统异常，不再向宿主发起新投递。
已交给宿主的群事件仍按原结果确认。普通消息在同一轮 SDK 注册内去重，断线重连保留记录，
重新注册后不跨轮去重。

钉钉渠道统一处理启动任务取消和直接 `stop()`。SDK 在收包时可能把取消当作网络故障，
渠道会在 5 秒的流任务等待预算内再次取消，打断重连退避。超限后告警并继续清理，
不代表第三方任务一定已退出，也不是整个渠道停机的时限。

单进程宿主为每次运行创建一个 `application/single.py::AgentPrewarmSync`。启动配置、渠道变更和本地配置
重载共用一个防抖任务，60 秒周期同步独立运行。发送前重新检查预热开关，读取当前已注册的渠道，
排除 ACP 和 A2A，去重并排序。首次启动周期任务前也接受 Web 保存回调。宿主在停止配置任务后、
停止 A2A 前调用 `stop()`：先拒绝迟到的预热请求，再取消并等待当前防抖和周期任务。
重复停止共用一次清理；清理完成后只有显式 `start()` 才重新接收请求。

`test_optional_channels_lifecycle.py` 验证资源归属、重试与清理。
`test_gateway_optional_channels_lifecycle.py` 通过真实进程验证装配抽取前后的 host 启停边界。
AgentOS Web Proxy 使用当前 runtime Cron 配置 helper，测试不再替换缺失的导入。
真实账号、SDK 和冻结包仍需单独验收。

## P3-A：本地凭据访问

`CredentialAccess`、`CredentialUpdateSink` 暴露最小不可变值，repr 不含 token。
模型分类同样使用注入的 service；自配模型不读取登录会话，也不触发刷新任务。
`assemble_services` 注入延迟 AuthService provider、LocalCredentialAccess，以及绑定同一
MessageHandler 的 `MessageHandlerCredentialUpdateSink`。登录 HTTP handler 与 Web/TUI/ACP
入站共享依赖；`MessagePreprocessor.with_credential_access()` 与
`MessageHandler.set_credential_access()` 是新的注入接缝。查找前删除调用方提供的
`_model_auth` 并记录告警，注入路径不能再次执行旧全局注入。
保留过期 token 20 秒刷新等待、仍可用 token 回退，以及业务用户与模型登录身份的区别。

未绑定的旧 helper 与 `register_auth_routes(app)` 保持兼容。退出登录先删除本地会话，再经原
AS 链路尽力通知，不承诺多 AS 可靠吊销。测试包括 `test_local_credential_access.py`、
`test_credential_pipeline_contract.py` 和 `test_auth_dependency_injection.py`。

## P3-B：Cron 与会话凭据绑定

登录来源的 Cron 模型在创建/更新时绑定凭据引用，执行时仅按该引用取凭据，不能按同名模型
借用账号。原 job 格式、调度和投递不变。`SessionLoginBindings` 适配现有
`session_owners.json` 持久化/TTL 与目录检查；保留非 Web 回退范围和登录提示，未登录 Web
请求不能借用记录的账号。绑定先于 MessageHandler 转发，公共凭据接口先于 Cron 调度接入。
`CronScheduler.set_credential_access()`、`CronController.set_credential_access()` 与
`MessageHandler` 构造参数 `session_login_bindings` 是新的注入接缝。`MessageHandler`
必须显式注入该接口，不再回退到全局会话主人存储；这是账号绑定，不是 Worker 归属。

测试包括 `test_session_login_bindings.py`、`test_cron_credential_access.py`、
`test_credential_network_contract.py` 和既有 Cron/登录回归。

## P3-C：配置保存副作用

`application/config_saved_effects.py::ConfigSavedEffectCoordinator` 协调原配置快照、AS reload、
预热、浏览器重启、proactive Cron 与主题同步副作用。
`_build_config_saved_callback` 保留薄工厂兼容，`sync_saved_topic_recommendation` 仍可从入口
导入；旧调用仍可传未使用的 `message_handler` 参数。重试时序、重启决策、请求上下文和
后台错误处理不变。

个人版 Web/TUI 仍由目标 AgentServer 持久化并 reload；远端保存成功不能调用协调器或二次
reload。协调器不写配置，不替代 OptionalChannels/CM 更新链。
测试包括 `test_config_saved_effects.py` 与使用真实工厂的 `test_config_save_legacy_worker.py`。

## 验证与回退

使用每个 worktree 独立的新 `.venv` 和 develop 未修改的锁文件。先记录基线，再验证每个
阶段的定向与全量测试。五个 PR 按启动/监听、协议运行时、可选渠道、单进程装配、
凭据/配置副作用顺序合入。每阶段同时包含调用方、测试和中英文文档；下一 PR 基于实际
合入后的 develop 重建并复跑验证。命令保留仓库 pytest 选项：

```bash
uv sync --frozen --extra test
uv run --frozen pytest tests --no-cov
uv run --frozen pytest st_test/testcases_gateway --no-cov
```

collection 前将 `JIUWENSWARM_HOME`、`JIUWENSWARM_DATA_DIR` 指向临时目录。
进程 ST 通过 `AGENT_GATEWAY_BIN`、`ST_GATEWAY_CONFIG_SRC` 选择当前 Python 和仓库模板。
外部账号/模型、真实母仓集成、冻结包和非 macOS 平台是独立门禁，skipped 不代表这些能力通过。

实际命令、结果、跳过/失败原因、源码/锁摘要与包来源保存在仓库外，不复用历史通过数字。
最终树须与验证参考树一致，五阶段线性排列，不含原大提交或额外 merge。
回退前停止当前进程，按依赖逆序撤回并验证工作区锁与端口复用。
本次不迁移存储 schema 或活连接。
