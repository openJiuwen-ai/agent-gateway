---
id: F_20261202_1604_personal-lifecycle
title: 个人版 AgentServer 终态恢复
type: F
author: ruiqiang2
author_email: renruiqiang@huawei.com
modules: [application, southbound, channel_manager/web]
files: [agent_gateway/southbound/orchestration/personal_lifecycle.py, agent_gateway/southbound/orchestration/client.py, agent_gateway/channel_manager/web/app_web_handlers.py]
designs: [D-20261126-1410-end-to-end-recovery]
design_note: 关联跨仓总设计；首版范围按 Gateway 评审及会话确认收窄。
---

# 个人版 AgentServer 终态恢复

固定目标个人版在装配时注入异步恢复回调才启用。回调接收观察到的旧实例 ID（缺省为 `None`），执行方负责幂等和停启顺序。Gateway 从当前南向连接消费 `terminal_failed`，后台合并重复触发，在同一固定地址重连并等执行就绪。已观察到旧实例 ID 时，新连接必须提供不同的新 ID。恢复状态通过 Web `connection.status` 查询，Gateway 自己的 Web ACK 不依赖南向状态。恢复期间的新请求不排队或自动重发。

首版不覆盖终态事件丢失、直接崩溃和冷启动缺失导致的进程拉起。CLI 未默认装配恢复回调；真实 Swarm 传输接口尚未交接，本分支未推断 IPC、HTTP 或子进程实现。

验证：以 `33f27d723` 为基线，在 macOS/Python 3.13 使用 worktree 锁定依赖及隔离数据目录。定向 376 项通过，覆盖静态南向、WebSocket 客户端及重连、Web handler、Gateway/ACP。以假 WebSocket 和假恢复适配器验证终态恢复；未运行真实 Swarm 或页面联调。

后续以 `dd2d00f68` 为基线，将个人版固定目标与 Runtime 路由接到同一 `TargetControl.resolve_target`；Runtime 续期、改绑和个人版进程恢复仍为独立能力。启动器回调的注入方式不变，通过个人版恢复适配器调用。使用相邻 Gateway 虚拟环境在 macOS/Python 3.13 运行静态南向、重连、Runtime 路由与重发预算定向测试，57 项通过。Swarm 真实适配未在本仓实现。
