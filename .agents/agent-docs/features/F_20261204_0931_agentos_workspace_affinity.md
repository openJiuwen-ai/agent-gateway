---
id: F_20261204_0931_agentos_workspace_affinity
title: 一体机 Gateway 按 workspace 接入和排程
type: F
author: Yoggaboomin
author_email: yutao131@huawei.com
modules: [agent_gateway/extensions/agentos, agent_gateway/cron]
files: [agent_gateway/extensions/agentos/workspace_affinity.py, agent_gateway/cron/scheduler.py]
designs: []
design_note: 依据用户提供的一体机 VIP 引导方案和已确认的固定 workspace 归属约束，设计文件不在本仓。
---

# 一体机 Gateway 按 workspace 接入和排程

本仓负责目标节点票据校验接入和用户任务排程；部署配置、连接头及验证步骤见[部署说明](../../../docs/zh/how-to/agentos-workspace-affinity.md)。Platform 负责签发和核销票据，调度器负责检查任务属主。两条链路没有相互依赖：无需用户在线，定时任务也能自行触发。

固定归属加上每节点单个 Gateway 使同一条用户任务只进入一个节点的队列。若节点停机，其他节点不替它执行。共享存储中没有 owner 的记录不清除，主动推荐的全局同步不创建或删除它们。调度归属采用 workspace 服务的按 owner 读取接口；按节点列举 workspace 仅用于运维。

`tests/integration/gateway/test_agentos_cron_placement.py` 在同一进程中构建两个 Gateway 调度器，以真实 HTTP 连接读取测试归属服务，共用模拟 etcd。它比较两个 AgentServer 测试客户端收到的 `session.create` 和 `chat.send`。握手用例覆盖真实 Web/TUI 入口的校验逻辑，以测试服务代替生产 Platform。真实客户端经 VIP 登录及物理多节点故障切换属于部署联调。
