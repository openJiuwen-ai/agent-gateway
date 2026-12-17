---
id: S_01_agentos-instance-admission
title: AgentOS 实例创建准入规约
type: S
author: ruiqiang2
author_email: renruiqiang@huawei.com
modules: [southbound/orchestration]
files: [agent_gateway/southbound/orchestration/agent_manager.py, agent_gateway/southbound/orchestration/managed_router.py]
---

# AgentOS 实例创建准入规约

最近一次修订：2026-12-04。

- 配额作用于 AgentOS 托管路由在当前 Gateway 进程中的逻辑 Agent key。保留在管理器中的 `CREATING`、`READY`、`FAILED` 记录都计数，覆盖所有用户和 Agent 类型。不同 key 即使共享同一 ADX 沙箱，也各算一个；不统计进程外或未跟踪的沙箱。
- 仅在目标 key 不存在时判断配额。正数上限下，当前占用大于或等于上限即拒绝，返回带 `AGENT_INSTANCE_LIMIT_REACHED` 标识的预创建错误；不创建占位，不调用 creator。`0` 表示不限。判定与 `CREATING` 占位使用同一把运行时锁，外部创建在锁外执行。
- 降限不驱逐已有实例，也不撤销已准入的创建。同 key 复用和等待机制不变；既有清理移除运行时记录后释放逻辑名额，不等待物理沙箱删除确认。后续新建按当时上限和占用数重新判断。
- 配置来源、校验、更新和查询不属于本规约。
