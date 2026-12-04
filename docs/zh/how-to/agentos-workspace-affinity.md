# 按 workspace 部署多节点 Gateway

一体机每台业务节点运行一个 AgentGateway，负责本机用户的 Web/TUI 连接和定时任务。客户端经 VIP 登录或续期，然后直连 PlatformGateway 返回的 `data.connection.gateway_url`。例如王某的 workspace 在 B，VIP 在 A，王某的聊天和定时任务都由 B 处理。

## 节点配置

在每台业务节点的 Gateway 服务环境设置以下变量并重启。示例使用节点 B 的真实 IP，节点 A 填自己的 IP。

```sh
JIUWENSWARM_RUNTIME_PROFILE=agentos
AGENTOS_WORKSPACE_AFFINITY=true
AGENTOS_NODE_IP=192.0.2.2
AGENTOS_PLATFORM_GATEWAY_URL=http://127.0.0.1:28090
AGENTOS_WORKSPACE_API_PORT=18889
```

将 Gateway 配置 `gateway.cron.store_backend` 设为 `etcd`，所有节点配置相同的 `etcd_endpoints` 和任务前缀。启用工作区服务 mTLS 的部署还需向 Gateway 传入 `AGENTOS_WORKSPACE_API_TLS=true` 和 `AGENTOS_WORKSPACE_API_TLS_CA`、`_CERT`、`_KEY` 对应的证书文件。每个节点使用一个本地 Gateway 实例目录，服务重启和更新须复用该目录，以便现有进程锁能排除同节点的重复实例。部署服务须在每个业务节点常驻，并监听客户端可达的节点地址。

## 登录和调度

将 `gateway.agentos.auth_enabled` 设为 `true`，把 `gateway.agentos.auth_service_url` 指向本机 PlatformGateway（默认 `http://127.0.0.1:28090`），以便原 token 的权限检查与新票据检查均在业务节点发起。

- 部署实现 `POST /api/v1/workspace/connection/verify` 的本机 PlatformGateway，启用既有 AgentOS 身份认证。PC 代理或 TUI 在 WebSocket 升级请求中发送 `Authorization: Bearer <access_token>` 和 `X-Workspace-Ticket: <data.connection.ticket>`。每次新连接经 VIP 领取新票。普通业务消息沿已建立的连接发送。
- 任务的 `user_id` 使用登录的 workspace 用户名。调度器通过本机 `agentos-workspace` 的 `GET /v1/workspaces/{owner}` 读取归属，只排程本机任务。归属未知时跳过新执行，工作区服务恢复后重新判断。无用户归属的历史记录保留，固定 ID 的全局主动推荐任务停止自动注册和执行。
- 验收时在 B 的用户下创建一分钟后触发的 Web 任务，让 A、B 同时在线，从 AgentServer 请求记录核对本轮 A 执行 0 次、B 执行 1 次。B 停机期间其任务暂停。切换 VIP 后检查 B 上的已有连接及下一轮定时任务。
