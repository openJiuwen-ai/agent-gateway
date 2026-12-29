# 按 workspace 部署多节点 Gateway

一体机每台业务节点运行一个 AgentGateway。假设小王的 workspace 在 B：客户端经 VIP 登录，拿到 B 的地址后连 B 聊天；即使小王离线，他的定时任务也只在 B 上运行。`AGENTOS_WORKSPACE_AFFINITY` 控制定时任务按节点分工，不改变聊天认证。

## 节点配置

在每台业务节点的 Gateway 服务环境设置以下变量并重启。示例使用节点 B 的真实 IP，节点 A 填自己的 IP。

```sh
JIUWENSWARM_RUNTIME_PROFILE=agentos
AGENTOS_WORKSPACE_AFFINITY=true
AGENTOS_NODE_IP=192.0.2.2
AGENTOS_WORKSPACE_API_PORT=18889
```

将 Gateway 配置 `gateway.cron.store_backend` 设为 `etcd`，所有节点配置相同的 `etcd_endpoints` 和任务前缀。启用工作区服务 mTLS 的部署还需向 Gateway 传入 `AGENTOS_WORKSPACE_API_TLS=true` 和 `AGENTOS_WORKSPACE_API_TLS_CA`、`_CERT`、`_KEY` 对应的证书文件。每个节点使用一个本地 Gateway 实例目录，服务重启和更新须复用该目录，以便现有进程锁能排除同节点的重复实例。部署服务须在每个业务节点常驻，并监听客户端可达的节点地址。

## 登录和调度

将 `gateway.agentos.auth_enabled` 设为 `true`，把 `gateway.agentos.auth_service_url` 指向部署的 PlatformGateway（例如 `http://127.0.0.1:28090`）。

- 聊天：Platform 查到 workspace 归属时，在登录响应的 `data.connection.node_ip` 返回节点 IP；查不到时登录仍可成功，但没有这个选址信息。PC 代理或 TUI 选择节点后，在 WebSocket 握手中携带 `Authorization: Bearer <access_token>`。Gateway 沿用 `/api/v1/auth/verify` 认证和原有的用户名校验。TUI 使用 IAM 返回的用户名建立连接身份，即使客户端没传 `X-User-Id` 或 `user_id`。Gateway 不要求 workspace 票据；若客户端连到其他节点，也不会因 workspace 归属而拒绝或重定向连接。
- 任务的 `user_id` 使用登录的 workspace 用户名。调度器通过本机 `agentos-workspace` 的 `GET /v1/workspaces/{owner}` 读取归属，只排程本机任务。归属未知时跳过新执行，工作区服务恢复后重新判断。无用户归属的历史记录保留，固定 ID 的全局主动推荐任务停止自动注册和执行。
- 验收时在 B 的用户下创建一分钟后触发的 Web 任务，让 A、B 同时在线，从 AgentServer 请求记录核对本轮 A 执行 0 次、B 执行 1 次。B 停机期间其任务暂停。切换 VIP 后检查 B 上的已有连接及下一轮定时任务。


## 防止同名重建账户继承定时任务（默认开启）

适用于开启 IAM 鉴权、所有节点共用 etcd Cron 的 Web/TUI 部署。仅当 Manager 校验返回当前有效账户的稳定、不可复用 `user_id`，且同一 `username` 同时只属于一个账户时启用。该功能不改变工作区路径或任务格式。

`gateway.cron.reconcile_owner_on_login` 默认为 `true`，所有节点应保持一致。显式设为 `false` 可关闭。无需迁移脚本或手工初始化。

- 首次通过 IAM 鉴权时，Gateway 仅写入用户名与 UUID 的绑定，不扫描、删除或重排存量任务。后续相同 UUID 登录保留任务。
- 已绑定的用户名换成新 UUID 时，Gateway 每批最多删除 127 个该用户名的旧任务（含已禁用任务），最后一批与绑定切换在同一事务提交。中途失败时，仅目标 UUID 可重试并继续清理。已替换的 UUID 不允许切回。存储异常、事务超限或持续冲突时拒绝接入。
- 默认绑定键为 `/jiuwenswarm/cron/jobs-owners/<URL 编码的 username>`（自定义任务前缀去掉末尾 `/` 后加 `-owners/`）。绑定不设租约，应与任务一起备份和恢复。

**隔离从首次绑定后生效。** 如果首次绑定前已删除并重建同名账户，Gateway 无法从旧任务识别原 UUID，新账户会保留这些任务。绑定记录丢失时也有同样的限制。

登录校验不依赖删除通知，也不撤销已建立的连接。若同时启用账户吊销订阅，延迟到达的旧账户删除通知不会按用户名清理已绑定到新 UUID 的任务。重建前应关闭旧连接、停止旧任务写入；新账户首次握手前已发出的执行或推送无法撤回。关闭开关不会恢复已删除的任务。
