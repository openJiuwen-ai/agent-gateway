---
id: F_20261221_1052_channel-mount-declarations
title: 统一启动期通道挂载模型
type: F
author: d-0771
author_email: dingyichen1@huawei.com
modules:
  - agent_gateway/application
  - agent_gateway/channel_manager
  - tests/unit_tests/gateway
files:
  - agent_gateway/channel_manager/catalog.py
  - agent_gateway/channel_manager/channel_manager.py
  - agent_gateway/application/channel_runtime.py
  - agent_gateway/application/channel_mount.py
  - agent_gateway/application/web_proxy_mount.py
  - agent_gateway/application/optional_channels.py
  - agent_gateway/application/single.py
  - agent_gateway/application/web.py
  - agent_gateway/application/tui_acp.py
  - tests/unit_tests/gateway/test_channel_catalog.py
  - tests/unit_tests/gateway/test_channel_runtime.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_channel_manager_config.py
designs: []
design_note: "方案二（统一启动期通道挂载模型）实施记录；前置方案一（部署 profile 与 StartupContext）已随 MR !1191 合入 upstream/develop。无独立设计文档入库。"
---

# 统一启动期通道挂载模型

基于已合入的部署 profile 与 `StartupContext`，将北向通道收敛为统一挂载模型：`ChannelSpec` + `ChannelRuntime` + 注册适配器 + 目录 `mount` 声明，覆盖 Web、TUI、ACP、A2A、IM、SSH 与 Web Proxy。实现拆为四个顺序提交（PR1 声明与 A2A 迁移、PR2 Web/TUI/ACP 挂载项、PR3 声明式配置回调与初始 reconcile、PR4 代理挂载项与统一停止），均保持对外端口、配置键、环境变量、默认入口集合与启停顺序不变。

## 实施内容

- **目录声明**：`ChannelMountDeclaration` 承载 `config_source`、`listen_ownership`、`inbound_mode`、`startup_stage`、`stop_mode`、`stop_timeout_sec`、`stop_family_first` 与 `preconditions`。TUI 声明前置条件 `WEB_REGISTERED`，ACP 声明 `TUI_REGISTERED` 与 `CLIENT_SUBSCRIBED`，表达「Web 注册先于 TUI、Web/TUI 注册先于 `client.set_channel_manager`、订阅完成后再外部注册 ACP」的顺序约束。
- **运行记录与适配器**：`ChannelSpec` 增加 `on_message`、`on_start`、`on_stop`，`ChannelRuntime` 记录 `on_stop`。`adapter_for_inbound` 在写入运行记录与构造通道前解析，非法挂载声明零副作用失败；`adapter.register` 异常统一回滚（仅注销本实例实际写入的精确键、停止已构造通道、移除运行记录并执行清理钩子，`ValueError` 键冲突保持跳过语义）。非 `SELF` 监听归属（如 TUI）注册即就绪，不自建通道 `start` 任务。
- **Web / TUI / ACP**：`assemble_web` 构建含首页事件回调的 `ChannelSpec`（保持先派发原回调再置首页事件的时机），注册移入 `ChannelMountPlan.mount_web_core` 经 `CustomInboundAdapter` 装配，再执行原 `start_web_core` 监听就绪与派发顺序；停机走原 `_stop_web_runtime`。`assemble_tui_acp` 只构建路由、`InboundQueue`、`ProtocolRuntime` 与 TUI/ACP spec；`ChannelMountPlan` 按目录顺序与前置门控挂载，`client.set_channel_manager` 由 `CLIENT_SUBSCRIBED` 前置条件一次性触发。TUI/ACP 运行记录卸载在 `TuiAcpAssembly.stop()` 内协议运行时与入站队列停止之后执行，ACP 只按精确键注销不重复 stop 共享运行时。
- **声明式配置回调与初始 reconcile**：`_apply_channel_config` 通过 `_family_appliers` 显式分派登记表驱动（WeLink 专属锁内 reader 流程、`web_proxy` 走代理挂载项、其余走 `_reconcile`），变更检测顺序 `_CONFIG_DETECT_ORDER` 与执行顺序 `_CONFIG_APPLY_ORDER` 保持原契约。初始配置在首页事件（5s 超时）+ 0.75s 后作为单次配置快照通过 `ChannelManager.commit_conf_snapshot` 原子提交并逐族 reconcile，不再逐键 `set_conf` 触发全量回调；失败族回滚空配置并调度退避重试，revision 变化（含提交前后用户写入）即放弃或跳过旧快照，用户写入优先。
- **Web Proxy 代理挂载项**：独立 `WebProxyMount` 持有 `ChannelRuntime` 记录（`registered=False`，不注册进 `ChannelManager`，不调用消息通道接口），承接原配置回调内联的 watcher/`WebPortManager`/resolver/ssl 重建逻辑与南向类型门禁，更新 `desired`/`effective`/`state`/`last_error`。
- **统一停止路径**：`stop_channels` 遍历目录声明，按 `stop_family_first` 先停族级共享资源（WeLink reader），再对本族全部运行记录前台停止（`background_wait=False`，DingTalk 保留先等启动任务退出再 `stop()`）。移除 feishu/xiaoyi 的 `pop_channels_by_id` 第二套停止实现与 `_await_channel_task_stopped`、DingTalk 显式停机特例；`stop_mode=BACKGROUND` 仅作用于配置变更替换。进程停机顺序仍保持 config_updater → `stop_configuration` → 预热任务取消 → `stop_a2a` → 协议任务取消 → `tui_assembly.stop` → Web 停止 → `stop_channels` → `services.stop`。

## 设计偏差与取舍

1. **`stop_a2a` 阶段入口保留**：若把 A2A 停止并入最后的 `stop_channels`，会把 A2A 停止移到协议运行时与 Web 之后，违反停机顺序不变约束与 ST `test_entrypoint_retains_optional_channel_stage_order` 断言。因此保留 `stop_a2a` 阶段调用位置（内部已走 `_runtimes` 与 `_stop_runtime` 统一停止路径），不独立实现第二套停止逻辑。
2. **Web Proxy 停机归属**：`WebChannel.stop()` 仍会兜底关闭 `web_registry_watcher` 并 `close_all()` `web_port_manager`，故 `stop_channels` 不重复关闭 Web Proxy 实例资源（避免重复 close 与测试计数翻倍），其生命周期状态通过 `WebProxyMount.runtime` 表达。
3. **A2A 停止超时与异常隔离（PR1 既有变更）**：A2A 任务取消等待 5s；通道 `stop()` 通过挂载声明 `stop_timeout_sec=None` 保留基线无超时优雅退出等待，避免统一 10s 超时截断 uvicorn 退出等待而跳过 `_pending` 唤醒与清理导致在途请求回复丢失。超时或异常记录日志并继续清理注销而非抛给调用方。影响仅限 `single.py` 内部停机流程，无对外 HTTP/RPC 契约变化；`stop_a2a` 调用方不再因 A2A 异常跳过其余停机与重启步骤。注销前校验精确键仍由本实例占用，启动任务取消或注册冲突跳过不会误删同键其它实例。
4. **代码结构收敛**：`run_single` 的预热逻辑收敛为 `AgentPrewarmSync`、TLS 上下文与 proactive 同步拆为辅助函数，`run_single` 由约 243 行降至 134 行，`assemble_web` 由约 162 行降至 121 行，均低于 150 行上限；冷启动护栏覆盖新增 `channel_mount` 与 `web_proxy_mount` 模块。

## 第二轮评审意见收敛

- **部分挂载失败清理**：`ChannelMountPlan.mount_protocol_channels` 在循环前即把 `assembly.unmount_instances` 绑定为捕获可变 `mounted` 列表的闭包，任意中途失败（TUI 已挂载、ACP 或路由 install 抛错）都能由 `TuiAcpAssembly.stop()` 按逆序 unmount；同时删除 `TuiAcpAssembly.stop()` 的 fallback 分支，只保留统一 unmount 路径。
- **Web 启动失败双重 stop 修复**：`_start_runtime` 的 `on_start` 失败分支不再调用 `on_stop`（`start_web_core` 内部已通过 `_stop_web_runtime` 停机），仅注销本实例已写入的键、移除运行记录并执行清理钩子；`_stop_web_listener` 额外在无 `start_task` 时直接返回，双保险避免重复 `web.stop()`。
- **路由 install 顺序**：`binding.install` 移出 `assemble_tui_acp` 主流程，改为 `TuiAcpAssembly.install_routes` 由挂载循环在 TUI 注册、`client.set_channel_manager` 与 ACP 外部注册完成后调用，恢复旧实现的相对顺序（`tui.register` → `client.subscribe` → `acp.register` → `route.install`），`gateway_routes_registered` 日志同步在 install 后记录。
- **WeLink reader 停机顺序**：`stop_channels` 先统一执行所有 `stop_family_first` 钩子再停止各族运行记录，恢复 reader 早于 dingtalk 与实例停止的顺序。
- **代码简化与口径统一**：`WebProxyMount.reconcile` 去掉未使用的 `force` 参数；抽出 `_apply_family_conf` 统一 commit、同步 `_last_channels_conf` 与按族 apply（initial、retry、reset 共用）；`start_a2a` 去掉预塞运行记录，仅由 `_start_runtime` 单一入口建记录，未接管前被取消的实例由 `stop_a2a` 兜底停止，`_on_start_failed_a2a` 挂载期与运行期两条触发路径互不重叠；注销统一走 `rt.adapter.unregister`（记录 `adapter` 引用）；三个重复 async 工厂闭包收敛为 `constant_factory`；更新 `adapter_for_inbound` / `channel_runtime` 过时注释、补齐 `channel_runtime.py` 末尾换行，并在目录 docstring 明确 `config_source`、`isolate_instance`、`retry_on_failure` 为尚未被运行时消费的预留声明。测试不再直接访问 `plan._gates`，改走公开 `mount_web_core` 入口。
- **确认保留的行为语义（已补测试与说明）**：
  1. *A2A 同键冲突策略*：A2A 经 `SharedInboundAdapter` 注册后，若 `ChannelKey('a2a', 'default')` 已被其它实例占用，不再沿用旧 `register_channel` 的静默覆盖（静默覆盖会让另一实例在仍在运行时失去注册表条目），而是抛 `ValueError`、记录 warning 并停止新建实例。仅在并发/重复装配同键时触发；与按 `ChannelKey` 精确注销同属防误删防误覆盖保护，在此明确记录为 A2A 兼容边界行为变化。
  2. *初始快照用户写入优先*：`set_conf` 或 `set_config` 在初始延迟窗口写入过的键会因 `_conf_revisions` 递增被跳过（跳过日志 `skipped stale initial config for changed family`），因为这些键已由该次写入自身的配置回调完成 reconcile；`set_config` 仅递增其 `previous | replacement` 集合中的键，初始快照中未被写入的其它族仍会正常挂载。新增 `test_set_config_during_initial_window_skips_only_written_families` 锁定该语义。

## 第三轮评审意见收敛

- **失败清理 revision 守卫**：`_reset_failed_channel` 新增 `expected_revision` 参数，仅当当前 `get_conf_revision` 等于本次失败 apply 提交产生的 revision（apply 前已确认的旧值 +1，commit 与检查之间无 await）时才提交空配置回滚；否则返回 `None`。初始 apply 与自动重试两处失败分支在拿到 `None` 时均跳过空配置回滚并放弃本次启动/重试任务（用户写入自身的回调已负责 reconcile），避免在 apply 等待期间用户保存的配置被空快照覆盖或被旧快照重试复活。回滚提交后的 revision 固定取 `expected_revision + 1`，清理 apply 期间的并发写入会使后续重试 revision 校验失效。
- **Web Proxy 半启动资源回收**：`WebProxyMount._start` 将 `manager.start()` 至 `watcher.start()` 的启动段纳入 try/except，异常时调用 `_cleanup_failed_start`：尽力 `watcher.stop()`（清除仍指向该 watcher 的引用）、`manager.close_all()` 并通过 `_reset_web_proxy_state()`（与 `_release` 共用）复位 `web_proxy_enabled` 等开关，全部清理异常只记日志不掩盖原始启动异常；`reconcile` 仍标记 `FAILED` 并上抛。避免 `set_conf` 快照回滚或初始配置回滚为空后残留 keeper task、监听端口及继续接入流量的半启动代理。

## 验证证据

- 单测（251 项通过，13.15s 内）：`test_application_assembly_contract.py`、`test_optional_channels_lifecycle.py`、`test_channel_runtime.py`、`test_channel_catalog.py`、`test_channel_catalog_coverage.py`、`test_web_proxy_router_startup.py`、`test_channel_manager_config.py`、`test_deployment_profile.py`、`test_runtime_client_assembly.py`、`test_channel_dispatch_contracts.py`、`test_persistent_web_bindings.py`；后续结构收敛后相关 6 个文件复跑 161 passed，`test_channel_manager_config.py` 4 passed。
- 集成测试：`tests/integration/gateway/test_listener_tls.py` 与 `test_link_tls_clients.py` 共 25 passed。
- 静态检查：`import_order_tool.py check --changed --base upstream/develop` 0 违规；代码与注释无新增章节号引用或通配符导入；新增/收敛方法均不超过 150 行。
- 进程级启停顺序验证：当前环境的 `openjiuwen` 包缺少上游源码引用的 `openjiuwen.core.extension.conflicts` / `openjiuwen.core.extension.install_state`，导致原样 ST 在 `_register_web_handlers` 阶段失败（在不含 PR2–PR4 改动的基线上同样复现，非本次引入）。改用仅跳过 `_register_web_handlers` 函数的真实子进程跑完整 `app_gateway.main()`、真实 Web/ProtocolRuntime 监听与停机，记录到的 10 个事件序列与 ST 期望完全一致：`['web.ready', 'start_a2a', 'install', 'protocol.ready', 'schedule_initial_configuration', 'stop_configuration', 'stop_a2a', 'protocol.stop', 'web.stop', 'stop_channels']`，进程退出码 0。完整原版 ST 仍待升级 `openjiuwen` 依赖后在 CI 或对齐环境复跑确认。

## 遗留

- 方案二之外的运行时配置 reconcile 业务语义、消息入站/出站管道与 A2A 数据面保持不动。
- 当前环境 `openjiuwen` 版本需同步到上游源码对应版本后复跑原版 ST（`st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py`）与全量启动黑盒测试。

## 2026-12-26 自监听渠道的启动状态归属

`OptionalChannels._run_channel` 在任务完成前写入运行结果，开始卸载后由停止流程维护状态。
完成回调只消费任务异常并通知原失败钩子。本次在 `0aca99c8d` 和候选上复跑原版可选渠道
进程级 ST 均通过；没有重验全量启动黑盒测试。复现、取舍与验证见
[启动任务与卸载的状态竞争](../bugfix/application/B_20261226_1845_channel-start-state.md)。

## 2026-12-30 卸载取消与同配置重试

`OptionalChannels` 在移出运行记录后负责完成该实例的停止、精确注销和资源清理，再向调用方传播取消。
配置回调保留未完成的差异应用，不把已发布的配置视为已经挂载，也不因一般中断强制重启同族其它实例。
复现、重试范围与双版本回归见[卸载期间取消配置保存](../bugfix/application/B_20261230_2100_channel-unmount-drain.md)。
