---
id: S_01_workspace_placement
title: 一体机 workspace 归属规约
type: S
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/extensions/agentos, agent_gateway/cron]
files: []
---

# 一体机 workspace 归属规约

本约束以一体机显式开启 workspace affinity、每节点仅一个调度器、用户归属固定为前提。个人版、企业版的默认路径不变。[部署参数和客户端协议](../../../../docs/zh/how-to/agentos-workspace-affinity.md)为公开契约。

- Web/TUI 建连沿用原有 AgentOS IAM Bearer token 认证与用户名校验，不受调度开关影响。TUI 以 IAM 返回的用户名作为连接身份，不依赖客户端声明 `X-User-Id` 或 `user_id`。Platform 登录成功时可选的 `data.connection.node_ip` 供客户端选址；握手不验 workspace 票据、不查节点归属。普通 HTTP 与既有行为保持不变。
- 定时任务定义在共享存储中；可运行性按 `user_id` 对应的 workspace 是否属于本机决定。手动执行和到点事件服从同一归属约束。归属未知不启动任务，不把查不到归属解释为用户删除任务。
- 已完成且尚未推送的结果遇到归属查询失败时，由当前进程延迟重试推送。确认属于本机且任务仍存在才补发；重试不会重新执行任务，也不保证 Gateway 重启后恢复。
- 用户不在线时定时任务仍可在其归属节点运行；不因 VIP 漂移搬迁，不提供跨节点补跑或端到端恰好一次执行保证。
