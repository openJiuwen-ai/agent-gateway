---
id: D-20261204-1625-agentos-instance-admission
title: AgentOS 单节点实例上限生命周期准入设计方案
slug: agentos-instance-admission
status: in-development
stage: active
approved-date: 2026-12-04
type: D
author: ruiqiang2
author_email: renruiqiang@huawei.com
reviewers: []
created: 2026-12-04
updated: 2026-12-04
domain: core
modules: [southbound/orchestration]
tags: [agentos, lifecycle, admission-control]
scope: AgentOS Gateway 进程内托管实例创建准入
related: []
files: []
---

# AgentOS 单节点实例上限生命周期准入设计方案

> **名称说明**　本文中的 `ManagedRouter` 指原托管客户端，现为 [`ManagedAgentClient`](../../../../../agent_gateway/southbound/orchestration/managed/client.py)。实例上限 `max_instances_per_node` 仍由该客户端提供给 `AgentManager`。 [!1372](https://gitcode.com/openJiuwen/agent-gateway/pull/1372) 中的 `ManagedRouter` 只负责实例选址，详见[托管客户端规约](../../../specs/southbound/S_02_adx-managed-client.md)。

## 背景、范围与装配事实

PR !571 已把 `gateway.agentos.max_instances_per_node` 传递到 `ManagedRouter.max_instances_per_node`；尚无消费此值的准入检查。AgentOS 扩展注册入口仅在 `agent_client.type=agentos_router` 时启用；实际装配链如下。ADX 是这条链路的控制面实现，不是另一条 AgentOS 生命周期。在该基线上未找到独立的 ADX 扩展注册入口；兼容类 `AgentOSRouterClient` 也继承同一个 `ManagedRouter`。

```mermaid
flowchart LR
    A[AgentOS 扩展] --> B[AdxRouterClient]
    B --> C[ManagedRouter: 已有只读上限]
    C --> D[AgentManager: 创建准入]
    C --> E[AdxControl: 沙箱操作]
```

本次只做生命周期准入；不重复传参、不新增模式开关，不改配置读取、校验、默认值、热更新来源或查询审计，也不改变个人版非托管路由。需保持 !571 的 `0` 不限约定。

## 方案与取舍

- **直接消费已有值。** `ManagedRouter` 将现有只读属性作为同步的限额读取回调供 `AgentManager` 使用。每次遇到新 key 时读取一次，不在管理器中缓存另一份配置；回调不持锁跨 I/O。未接入策略的管理器保持原行为。为不存在的独立装配增加开关，或在 AgentOS 扩展重复传值，均没有必要。
- **以进程内的逻辑 Agent key 计数。** 统计 `AgentManager` 中仍保留的 `CREATING`、`READY` 和 `FAILED` 记录。创建中记录占用名额以防并发越限；失败记录在既有回收前保守占用。若启用会话维度，不同 key 即使共享一个物理沙箱，也分别计数。删除运行时记录就释放逻辑名额，不等待 ADX 确认物理删除，也不盘点当前进程未跟踪的远端沙箱。若需求是限制 **ADX 物理沙箱总数**，需要改在物理创建/回收边界做预留和释放，而不是在 `AgentManager` 简单计数。
- **锁内拒绝，不排队也不驱逐。** `get_or_create_agent()` 在现有运行时锁内先查目标 key；只有无记录、需要新增时才比较 `count >= limit`。达到正数上限则抛出可重试的预创建异常，保留稳定的限额拒绝标识，不写入 `CREATING` 或调用 creator。通过则在同一锁内写入 `CREATING`；实际创建在锁外执行。已有 key 的复用、等待或失败处理保持现状。下调上限不取消在途创建、不删旧实例，也不关停正常清理；后续新请求重新判断，低于上限或调高额度后即可继续创建。

备选：在路由层读取计数后再调用 `get_or_create_agent()`，检查与占位之间有竞态，不采用。物理沙箱预留与逻辑 key 计数不是等价实现；是否采用前者取决于所需计数口径。

## 验收与开发交接

| 场景 | 测试边界与通过条件 |
| --- | --- |
| 正数上限已满 | AgentManager 公开创建接口拒绝不同新 key；creator 未调用、没有留下失败记录；已有 key 仍返回原实例 |
| 并发争最后一个名额 | 用事件阻塞首个 creator；竞争请求被拒绝，首个请求可正常完成 |
| 下调与恢复 | 用可控上限来源从 2 降到 1；两个已建实例仍可用，计数等于或高于新值时拒绝；正常释放或调高后相同被拒请求可重试 |
| 真实 AgentOS 装配 | 经 AgentOS 扩展构造的 `AdxRouterClient` 公共创建入口，用替身 ADX 控制面验证正数上限时拒绝且无远端 create、0 时不限制 |

确认后在南向编排层落地，补当前契约与 feature 记录；不改 YAML、配置加载器或现有传参。测试不声称覆盖真实 ADX 环境或 ETCD 热更新。

## 日期评审与修订

| 日期 | 参与方 | 结论 |
| --- | --- | --- |
| 2026-12-04 | 用户（当前会话） | 同意进入轻量设计，确认 AgentManager 及实际客户端链路作为测试入口。 |
| 2026-12-04 | 用户（当前会话） | 选择先修订设计，指出 AgentOS 已通过 ADX 做生命周期管理。修订稿核实当前链路已传参，移除重复装配的提案。 |
| 2026-12-04 | 用户（当前会话） | 确认按逻辑 Agent key 计数并进入实现。 |
