# 命令行与环境变量参考

本文列出 `agent-gateway` 的命令行参数、环境变量、配置文件与运行时目录。

## 命令行参数

入口：`agent-gateway`（Gateway + 频道）与 `agent-gateway-acp`（ACP 桥接）。

| 参数 | 默认值 | 说明 |
| --- | --- | --- |
| `-u, --agent-server-url <URL>` | 由 `AGENT_SERVER_URL` 或 HOST/PORT 拼出 | 下游 AgentServer WebSocket URL，优先级最高 |
| `-H, --host <HOST>` | `WEB_HOST` 或 `127.0.0.1` | WebChannel 绑定地址 |
| `-p, --port <PORT>` | `WEB_PORT` 或 `19000` | WebChannel 绑定端口 |
| `--web-path <PATH>` | `WEB_PATH` 或 `/ws` | WebChannel WebSocket 路径 |
| `--name <name>` | 无 | 启动 `instances.yaml` 中的命名实例 |
| `--dotenv <path>` | 无 | 启动时从指定 `.env` 加载环境变量（仅启动阶段生效） |
| `-h, --help` | 无 | 显示帮助并退出 |

## 环境变量

### 下游 AgentServer

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AGENT_SERVER_URL` | 未设置 | 下游 WebSocket URL，优先级最高 |
| `AGENT_SERVER_HOST` | `127.0.0.1` | 未设置 URL 时用于拼接 `ws://host:port` |
| `AGENT_SERVER_PORT` / `AGENT_PORT` | `18092` | 下游端口 |
| `AGENT_CONNECT_RETRY` | `20` | 下游连接重试次数；目标是回环地址（`127.0.0.1` / `localhost` / `::1`）时强制提升到至少 `240`（约 60s） |
| `AGENT_CONNECT_RETRY_INTERVAL` | `3` | 重试间隔上限（秒）；回环地址按 0.05s 起指数退避，上限 0.25s |

### 上游入口

AG-UI 随 WebChannel 默认启用，`/api/ag-ui/run` 默认接受任意 Origin。设置 `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` 后，预检和运行请求均使用 `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS` 校验来源。企业 runtime 部署须在每轮提供平台会话、组织和 Agent 信息，详见[企业版用户面认证](../AG-UI.md#企业版用户面认证)。

WebChannel 根据部署形态和 Gateway 数据库配置自动选择 AG-UI 线程存储。个人版沿用本地 SQLite，企业分布式、主备或多副本部署必须使用共享数据库。详见[跨副本续跑与存储切换](../AG-UI.md#跨副本续跑与存储切换)。

WebChannel 使用 `--host` 或 `WEB_HOST`，动态端口使用 `channels.web_proxy.listen_host`。启用 Web TLS 后，Gateway 不再额外提供明文入口。一体机部署脚本会将两个监听地址设为 `127.0.0.1`，外部通过 Nginx 使用 HTTPS/WSS。无证书部署沿用原 HTTP/WS 配置。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `WEB_HOST` | `127.0.0.1` | WebChannel 绑定地址 |
| `WEB_PORT` | `19000` | WebChannel 端口 |
| `WEB_PATH` | `/ws` | WebChannel WebSocket 路径 |
| `WEB_WS_PERMESSAGE_DEFLATE` | 关闭 | 网关 WebSocket 是否启用 permessage-deflate 帧压缩。压缩需对每帧做 zlib，内网 / 单机部署下 CPU 开销大于带宽收益，因此默认关闭；公网弱网部署可设为 `1` 开启 |
| `GATEWAY_HOST` | `127.0.0.1` | TUI 路由绑定地址 |
| `GATEWAY_PORT` | `19001` | TUI 路由端口；固定默认值，同机并行多实例时需显式分配 |
| `GATEWAY_URL` | 未设置 | 部分扩展使用的 Gateway 对外地址 |
| `AGENT_GATEWAY_FORWARD_UNKNOWN_METHODS` | 开启 | Web（`/ws`）、ACP（`/acp`）与 TUI（`/tui`）入口是否把网关未登记的方法按原方法名透传给 AgentServer。方法集合归 AgentServer，网关只拦截保留前缀、企业版禁写方法与个人版团队控制面方法。设为 `0` / `false` / `no` / `off` 恢复“仅静态白名单转发”的严格模式，用于灰度与回滚 |
| `A2A_SERVER_ENABLED` | 未启用 | 设为 `1` / `true` 时启用 A2A 入口 |
| `A2A_SERVER_HOST` | `127.0.0.1` | A2A 监听地址 |
| `A2A_SERVER_PORT` | `19100` | A2A 监听端口 |
| `A2A_SERVER_PATH` | `/a2a` | A2A RPC 路径 |
| `A2A_SERVER_CARD_PATH` | `/.well-known/agent-card.json` | Agent Card 路径 |
| `A2A_SERVER_EXTENDED_CARD_PATH` | `/agent/authenticatedExtendedCard` | 扩展 Agent Card 路径 |
| `A2A_SERVER_PROTOCOL_VERSION` | `1.0.0` | A2A 协议版本 |
| `A2A_SERVER_REQUEST_TIMEOUT_SEC` | `600` | A2A 请求等待消息的空闲超时（秒）；每收到一条非终态消息重置计时，超时后任务按失败结束。非法或非正值回退默认值 |

### 工作区与运行时

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `AGENT_GATEWAY_HOME` | 用户主目录 | 用户主目录；实例根目录为其下的 `.jiuwenswarm` |
| `AGENT_GATEWAY_DATA_DIR` | 未设置 | 直接指定实例根目录，优先级高于 `AGENT_GATEWAY_HOME` |
| `AGENT_GATEWAY_RUNTIME_WORKSPACE_READY` | 未设置 | 内部标记；由桌面端等父进程设置，避免重复初始化工作区 |
| `JIUWEN_HARMONY_RUNTIME` | 未设置 | 鸿蒙应用外壳在进程启动前注入 `1`，由外壳保证单实例和配置初始化顺序。请勿写入 `.env` |
| `AGENT_GATEWAY_CONFIG_DIR` | 未设置 | Gateway 专用配置目录，文件名固定为 `config-gateway.yaml`。相对路径按配置目录解析，必须在 Gateway 进程启动前设置 |
| `BROWSER_PROFILE_NAME` | `jiuwenclaw` | 浏览器相关功能的 profile 名称 |

### 健康检查 / 心跳

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HEALTH_CHECK_INTERVAL` / `HEARTBEAT_INTERVAL` | `config-gateway.yaml` 的 `health_check.every`，否则 `60` | 检查间隔（秒） |
| `HEALTH_CHECK_TIMEOUT` | 未设置 | 单次检查超时（秒） |
| `HEALTH_CHECK_RELAY_CHANNEL_ID` / `HEARTBEAT_RELAY_CHANNEL_ID` | `config-gateway.yaml` 的 `health_check.target`，否则 `web` | 结果回传频道 |

### 兼容说明

为兼容已有部署，Gateway 仍会读取旧变量名；新部署请使用 `AGENT_GATEWAY_*`。

- 新旧名同时设置且取值不同时：路径类变量直接报错；其他变量以新名为准，并告警一次。空白取值一律视为未设置，会继续回退后面的名字。
- 与 JiuwenSwarm AgentServer 一起部署时，请确保 Gateway 和 AgentServer 使用相同的数据目录、文件下载密钥等共享值。
- 与其他 harness 一起部署时，请用 `AGENT_GATEWAY_DATA_DIR` 显式指定 Gateway 的数据目录。harness 自己使用的 `JIUWENSWARM_*` 变量（例如 agent-core 读取的 `JIUWENSWARM_DATA_DIR`）只设给 harness 进程，不要传给 Gateway。
- Gateway 注入给 AgentServer 的 JWS 专属变量保持原变量名。

仓库根目录的 `.env.example` 是独立部署和其他 harness 接入的参考模板，不是 JiuwenSwarm 的 `.env` 模板。要让配置生效，请复制到 `<数据根>/config/.env`（默认 `~/.jiuwenswarm/config/.env`），或启动时用 `--dotenv <path>` 指定；也可以直接导出变量。个人版的 `.env` 跟随 `AGENT_GATEWAY_DATA_DIR` / `AGENT_GATEWAY_HOME`，不跟随 `AGENT_GATEWAY_CONFIG_DIR`。AgentOS 部署读取 `<workspace>/config/.env`，与 AgentServer 共用。JiuwenSwarm 部署请使用 JiuwenSwarm 自己的 `.env.template` 和启动器。

## 配置文件

Gateway 默认读取 `<root>/config/config-gateway.yaml`，与 AgentServer 的 `config.yaml` 分开存放。

可以用 `AGENT_GATEWAY_CONFIG_DIR` 指定独立配置目录。`logging.yaml` 仍按默认配置目录读取。

该变量必须在 Gateway 进程启动前注入（systemd/drop-in、启动命令或早期 `--dotenv`）。`agent_gateway.common.config` 会在导入时绑定配置路径，不支持在进程运行中动态修改该变量来切换配置文件；请勿在 import 之后再修改，否则可能出现读写路径不一致。

配置文件缺失时，Gateway 回退读取内置的 `config.yaml` 模板。独立启动时仅在缺少配置的情况下安装该模板。鸿蒙托管模式下，若沙箱拒绝硬链接，Gateway 会重新检查目标，再将已写完的临时文件移到目标路径。外壳须确保同一时间只有一个进程初始化该文件。

以下示例展示常用配置项。

```yaml
channels: {}          # 仅初始化此处出现的 IM 频道
health_check:
  every: 60           # 健康检查间隔（秒）
  target: web         # 结果回传频道
```

## 运行时目录

| 路径 | 内容 |
| --- | --- |
| `<root>/config/config-gateway.yaml` | Gateway / 频道配置 |
| `<root>/profile/agent/sessions/` | 会话数据（由 AgentServer 写入） |
| `<root>/logs/gateway/` | 网关进程的日志（`gateway.log`、`context_usage.jsonl` 等）；网关包自带的日志 handler 写在 `logs/gateway/agent_gateway/` |
| `<root>/.gateway.lock` | Gateway 进程诊断信息。桌面端另在 `.gateway.lock.lock` 上持有系统锁，鸿蒙托管模式由应用外壳负责互斥 |
| `<root>/profile/gateway/cron/cron_jobs.json` | 定时任务存储（Gateway 维护） |

其中 `<root>` = `AGENT_GATEWAY_DATA_DIR`（若设置），否则为 `AGENT_GATEWAY_HOME/.jiuwenswarm`。

企业版只将 `<root>/profile/` 挂到共享 PVC/NFS；`config/`、`logs/`、`auth/`、`runtime/`
等系统路径仍位于平铺数据根，并由各 Pod 私有持有，不挂载整个数据根。个人版使用相同
路径。运行日志即使包含业务事件也属于系统运行态；例如 `context_usage.jsonl` 写入
`logs/gateway/`，企业版通过 stdout 采集留存。

从早期平铺版本升级时，已知的持久业务目录会迁入 `profile/`；在平台支持时，旧路径会
保留为软链接。系统目录和旧日志留在原位，不迁移也不建链接。未发布的 `domain/infra` 中间布局不属于支持的升级路径。

## 退出行为

| 场景 | 行为 |
| --- | --- |
| 工作区锁已被占用 | 输出 `[App] Another Gateway is already serving this workspace`，以非零状态退出 |
| `--name` 指定的实例不存在或工作区缺失 | 启动前报错并以非零状态退出 |
| `Ctrl+C` | 关闭 WebChannel、频道与后台任务后退出 |

---

## 返回导航

- [返回文档首页](../../README.md)
- [快速开始](../tutorial/01-quick-start.md)
- [单机多实例](../how-to/run-multiple-instances.md)

## Runtime 模式使用 ADX 原生入口

在 `GATEWAY_AGENT_CLIENT_MODE=runtime` 下设置以下环境变量，修改后重启 Gateway。单个进程使用一个租户和一个业务端口。

| 变量 | 说明 |
|---|---|
| `GATEWAY_RUNTIME_ADX_ENABLED` | 未设置、空串或纯空白时默认关闭，设置 true 启用 |
| `GATEWAY_RUNTIME_ADX_INGRESS_URL` | 启用时必填，受信 HTTPS 来源，如 `https://ingress.example.org`，可指定入口端口 |
| `GATEWAY_RUNTIME_ADX_AGENT_PORT` | 沙箱内 AgentServer HTTP 端口，默认 8766 |
| `GATEWAY_RUNTIME_ADX_INGRESS_KEY` | 启用时必填，通过密钥管理服务注入租户入口密钥 |

Runtime 返回的 SSE 地址须为 `{来源}/{pod_id}/{业务端口}/api/v1/events/stream`。Gateway 仅向校验通过的实例发送 X-Auth。路由管理和无路由操作不携带该密钥。证书必须受 HTTP 客户端信任。启用强制链路 mTLS 时无法同时启用此入口。

该配置仅适用于 Runtime 委托路由。静态 HTTP 和一体机 `adx_router` 不读取此配置。显式管理广播按完整实例地址发送，排除默认无路由地址。若已配置 `JIUWENSWARM_AGENT_RPC_TOKEN`，请保证目标 AgentServer 的服务凭据与 Gateway 一致。

使用 `initialize`、`agent.reload_config` 等无路由调用时，请将 `GATEWAY_RUNTIME_DEFAULT_HTTP_BASE` 配置为可直连的 AgentServer HTTP 地址。ADX 入口根地址缺少实例路径，这些调用也不携带入口密钥。
