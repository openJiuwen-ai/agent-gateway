---
id: F_20261204_0931_agentos_workspace_affinity
title: 一体机 Gateway 按 workspace 接入和排程
type: F
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/channel_manager/web, agent_gateway/cron, agent_gateway/extensions/agentos, agent_gateway/routing]
files: [agent_gateway/channel_manager/web/web_channel_app.py, agent_gateway/cron/scheduler.py, agent_gateway/extensions/agentos/workspace_affinity.py, agent_gateway/routing/protocol_runtime.py]
designs: []
design_note: 依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。
---

# 一体机 Gateway 按 workspace 接入和排程

原方案在 IAM 认证后还要核销 workspace 票据。Platform !505（`4089f4b`）登录时不签发该票据，查到归属时才追加 `data.connection.{node_id,node_ip}`。客户端按返回的节点信息选址。此次保留 Web/TUI 的 IAM 认证，移除票据检查；TUI 将 IAM 返回的用户名直接绑定到本次 WebSocket，以免只带 token 的连接丢失会话和 workspace 身份。连错节点时 Gateway 不按归属拒绝或重定向。定时任务的节点判断不变。

调度器独立负责检查定时任务属主；即使客户端不在线，仍只由 workspace 所属节点排程。聊天认证与任务归属是两条独立链路。部署参数和步骤见[部署说明](../../../docs/zh/how-to/agentos-workspace-affinity.md)。

固定归属加上每节点单个 Gateway 使同一条用户任务只进入一个节点的队列。若节点停机，其他节点不替它执行。共享存储中没有 owner 的记录不清除，主动推荐的全局同步不创建或删除它们。调度归属采用 workspace 服务的按 owner 读取接口；按节点列举 workspace 仅用于运维。

`tests/integration/gateway/test_agentos_cron_placement.py` 在同一进程中构建两个 Gateway 调度器，以真实 HTTP 连接读取测试归属服务，共用模拟 etcd。它比较两个 AgentServer 测试客户端收到的 `session.create` 和 `chat.send`。聊天握手回归覆盖 Web/TUI 在 workspace affinity 开启时仍可仅凭原有 IAM Bearer token 认证，且无效 token 仍被拒绝。真实客户端经 VIP 登录及物理多节点故障切换属于部署联调。

2026-12-08 将本次补丁分别应用到 `develop`（`c9862e86e`）和 `release/0.1.1`（`4a8ee6b9e`）的隔离副本，在同一 Python 3.12 环境运行 IAM、聊天握手与身份绑定、TUI 路由、cron 调度与 etcd 存储、双节点排程定向回归：分别通过 324 项和 323 项。双节点用例中，归属 B 的任务仅由 B 发出一次 `chat.send`，A 未发出请求。未使用真实 Platform 或物理一体机。
