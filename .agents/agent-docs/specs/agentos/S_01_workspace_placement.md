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

- Web/TUI 建连先通过原 IAM 与身份绑定，再由业务节点本机 PlatformGateway 核对原 Bearer 与一次性票据。只有平台返回的 workspace 与已认证用户名一致时才放行业务。普通 HTTP 不参与票据核销。
- 定时任务定义在共享存储中；可运行性按 `user_id` 对应的 workspace 是否属于本机决定。手动执行和到点事件服从同一归属约束。归属未知不启动任务，不把查不到归属解释为用户删除任务。
- 用户不在线时定时任务仍可在其归属节点运行；不因 VIP 漂移搬迁，不提供跨节点补跑或端到端恰好一次执行保证。
