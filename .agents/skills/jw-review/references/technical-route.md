# agent-gateway 技术定位与模块检视参考

依据本仓 `68d98eab5f2bde7bc804c560d9e2c32121d58130` 的实际代码与 `docs/zh/` 整理（2026-12-01）。
这是检视导航，不是全仓代码审计，也不替代模块维护的权威规约。待审版本发生变化时重新读取实际文件；不要硬编码本文未列出的能力值、默认值或状态数量。

## 仓库定位

包发布名为 `agent-gateway`（模块 `agent_gateway`），Python 范围以根 `pyproject.toml` 为准；当前为 `>=3.11,<3.15`。
它是 AgentServer 的渠道/协议前置网关：多渠道接入（Web/TUI/ACP/IM）、消息管道与路由转发、E2A 南向协议代理、
定时任务/心跳/配置轮询、存储屏蔽层、扩展运行时与企业版平面。不承担 Agent 执行原语（agent-core），
也不复制母仓 jiuwenswarm 的产品逻辑；代码层面禁止反向 import jiuwenswarm（守卫脚本 `scripts/check_no_jiuwenswarm_import.py`）。
上游 `openjiuwen`（agent-core）与 `openjiuwen-e2a`（agent-protocol）在 `[tool.uv.sources]` 以 git+rev 钉住。

上述渠道列表描述现有架构，不代表所有渠道都需要同步新增能力。跨渠道一致性检视以
根 [AGENTS.md 的维护范围](../../../../AGENTS.md#maintenance-scope) 为准。

## 模块与依据导航

表中路径均为当前真实存在的入口。先读变更所在模块，再向下读取实际影响的子目录。
集中 spec（`.agents/agent-docs/specs/`）正在建立；找不到相应规约时记录缺口，使用真实导出、`docs/zh/reference/` 和行为测试，不虚构模块规范。

| 模块 | 技术职责与需审视的边界 | 入口与文档 |
|---|---|---|
| `application`、`startup`、`transport` | 装配根：单进程服务图、分阶段启停、uvicorn 监听（不含应用初始化）；核对启动顺序、失败回滚与单实例锁。 | [single.py](../../../../agent_gateway/application/single.py)、[bootstrap.py](../../../../agent_gateway/startup/bootstrap.py)、[lifecycle.py](../../../../agent_gateway/startup/lifecycle.py)、[gateway_lock.py](../../../../agent_gateway/gateway_lock.py) |
| `routing`、`southbound` | 协议运行时与南向路由：E2A 代理、会话映射、AgentServer 客户端选择；南向内部契约是跨模块边界，错误码为字符串常量。 | [protocol_runtime.py](../../../../agent_gateway/routing/protocol_runtime.py)、[e2a_proxy.py](../../../../agent_gateway/routing/e2a_proxy.py)、[contracts.py](../../../../agent_gateway/southbound/contracts.py)、[agent_client_mode.py](../../../../agent_gateway/agent_client_mode.py)；[E2A 协议](../../../../docs/zh/reference/e2a-protocol.md) |
| `channel_manager`、`im_pipeline`、`message_handler` | 渠道抽象（惰性导出）与 IM 出入站管道、消息转发分派；核对渠道生命周期、绑定锁与消息顺序。 | [channel_manager.py](../../../../agent_gateway/channel_manager/channel_manager.py)、[im_inbound.py](../../../../agent_gateway/im_pipeline/im_inbound.py)、[message_handler.py](../../../../agent_gateway/message_handler/message_handler.py) |
| `cron`、`heartbeat`、`config_poll`、`runtime` | 定时任务统一在 `cron/`：模型与纯规则在 `domain/`、协议与后端及认领 SQL 在 `storage/`、投递路由与直播帧在 `delivery/`，Controller/Scheduler/统一工厂留在顶层；`runtime` 仅保留非 cron 共享子集与 cron SDK 包级导出，不混用两套状态。 | [cron/controller.py](../../../../agent_gateway/cron/controller.py)、[cron/factory.py](../../../../agent_gateway/cron/factory.py)、[heartbeat/proxy.py](../../../../agent_gateway/heartbeat/proxy.py)、[config_poll/scheduler.py](../../../../agent_gateway/config_poll/scheduler.py) |
| `storage`、`storage_assembly`、`config` | Persistent/Ephemeral 存储屏蔽层、按 edition 装配 backend、配置域 Repository；核对存储隔离、revision 与装配边界。 | [storage/access.py](../../../../agent_gateway/storage/access.py)、[storage_assembly/setup.py](../../../../agent_gateway/storage_assembly/setup.py)、[config/section.py](../../../../agent_gateway/config/section.py) |
| `auth`、`enterprise` | OAuth 登录与会话凭据（id_token 后台续期）、企业平面与 edition 闸门；plane 装配失败抛错不回退。 | [auth/service.py](../../../../agent_gateway/auth/service.py)、[edition.py](../../../../agent_gateway/enterprise/edition.py)、[plane.py](../../../../agent_gateway/enterprise/plane.py)；[鉴权说明](../../../../docs/zh/explanation/authentication.md) |
| `extensions`、`extensions_v2` | V1 扩展资产（SSH 认证、agentos/adx、loader/sdk）与 V2 扩展运行时（握手/帧/HTTP 拦截，fail-open）；两套机制不混用。 | [extensions/manager.py](../../../../agent_gateway/extensions/manager.py)、[extensions_v2/assembly.py](../../../../agent_gateway/extensions_v2/assembly.py) |
| `hooks`、`health_check` | 会话生命周期 hooks（串行、失败不阻塞）、服务探活。 | [hooks/handler.py](../../../../agent_gateway/hooks/handler.py) |
| `common`、`telemetry`、`trace_context` | 无状态公共真源（配置读取、日志初始化、协议方法）、请求级 tracing/OTLP 与 W3C trace 传播；观测不得阻塞业务。 | [common/config.py](../../../../agent_gateway/common/config.py)、[logging_setup.py](../../../../agent_gateway/common/logging_setup.py)、[telemetry.py](../../../../agent_gateway/telemetry.py)；[日志参考](../../../../docs/zh/reference/logging.md) |
| 顶层入口 | `app_gateway.py` 独立进程 main()；`dotenv_early.py` 早期 --dotenv 只读加载；`cleanup.py` 过期数据清理；`lifecycle_errors.py` 与 AgentServer 共享的 LifecycleError。 | [app_gateway.py](../../../../agent_gateway/app_gateway.py)、[lifecycle_errors.py](../../../../agent_gateway/lifecycle_errors.py) |

启动链：`app_gateway` → `startup.bootstrap`（早期 env/日志/工作区）→ `application.single` →
`routing` / `channel_manager` / `message_handler` → `southbound`；`common` / `storage` 为底层，
`extensions_v2` 由 WebChannel 触发。整体架构见 [architecture.md](../../../../docs/zh/explanation/architecture.md)。

## 重点审视边界

- 装配与生命周期：沿 `application/single.py`、`services.py` 追踪服务图与分阶段启停；核对启动失败回滚、
  单实例锁、hooks 串行语义与清理路径，不旁路装配造第二套执行环。
- 南向契约：`southbound/contracts.py` 是网关与 AgentServer 的内部边界；改字段/错误码需核对
  `routing/e2a_proxy.py`、`agent_client.py` 与对端实际消费。错误码是字符串常量（如 SERVICE_UNAVAILABLE_CODE），无全局枚举，不虚构统一错误码体系。
- 渠道与消息：渠道惰性导出、IM 绑定锁、出入站管道顺序；新增渠道检查注册、生命周期与 extensions_v2 触发点。
- 企业闸门：`edition.is_enterprise()` 读 `JIUWENSWARM_EDITION`；企业表在 `config/enterprise`、`enterprise/db`，
  `storage_assembly` 仅企业版装配 DB。开源路径不得依赖企业装配，企业装配失败不回退到开源行为。
- 依赖边界：禁止 import jiuwenswarm（AST 守卫脚本，基线只减不增）；openjiuwen import 集中在
  extensions_v2、config/enterprise、enterprise/db、hooks/executor、common/security 等，e2a import 散布渠道/路由/南向。
  升级上游 rev 时核对这些消费点与 `[tool.uv.sources]` 注释约定。
- 日志与错误：标准 logging（`logging.getLogger(__name__)`，装配层 `getLogger("gateway")`），
  统一初始化 `common/logging_setup.py`；独立部署下 `__name__` 树未挂 gateway 树是已知缺口（见日志参考），不擅自改变。
  异常体系为 LifecycleError + 各域自定义异常（storage/errors.py、OAuthError 等），不引入第二套全局错误模型。

## 验证和文档口径

- `run_tests.sh -u`（tests/unit_tests）、`-i`（tests/integration）、`-p`（xdist 并行）是测试入口依据；
  `pytest.ini` 默认带 cov、asyncio auto、filterwarnings=error。单测不依赖真实网络/密钥；
  integration 与 `st_test` 黑盒需要真实服务时如实说明（st_test/testcases_gateway 用内置 StubAgentServer，
  testcases_integration 拉真实 agentserver+gateway）。
- 本地禁止格式化与静态检查，模块中此类命令不构成执行授权。检视本身保持候选只读，文档漂移作为问题交接给开发处理。
- 公共变化检查 `docs/zh/`（权威源）与 `docs/en/`（对称）、examples 与导出；Diátaxis 四类归位见 CONTRIBUTING.md。
- 跨仓兼容需说明实际核对的上游 rev 与下游版本；只读仓内测试不能声称 jiuwenswarm/AgentServer 已完成端到端验证。
