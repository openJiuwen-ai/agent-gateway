---
id: D-20261225-1045-managed-router-channel-boundary
title: 解除托管路由对北向渠道实现的依赖
slug: managed-router-channel-boundary
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: [mingo007]
created: 2026-12-25
updated: 2026-12-25
domain: routing
modules: [application, channel_manager, southbound/orchestration/managed, extensions/adx]
tags: [dependency-direction, lifecycle, channel-binding]
scope: 将渠道握手认证、连接事件订阅和渠道快照策略的装配从 ManagedRouter 移回应用装配层，同时保留现有渠道同步与扩展客户端兼容行为
related: [D-20261210-1341-agentos-auth-revocation]
approved-date: 2026-12-25
type: D
files: []
---

# 解除托管路由对北向渠道实现的依赖

> **名称说明**　本文中的 `ManagedRouter` 和 `managed/router.py` 指原托管客户端及其实现文件。渠道绑定请从 [应用层 `bind_channel_runtime`](../../../../../agent_gateway/application/channel_mount.py) 跟到 [`managed/client.py` 中的 `ManagedAgentClient.bind_channel_runtime`](../../../../../agent_gateway/southbound/orchestration/managed/client.py)。 [!1372](https://gitcode.com/openJiuwen/agent-gateway/pull/1372) 中的 `ManagedRouter` 只负责实例选址，详见[托管客户端规约](../../../specs/southbound/S_02_adx-managed-client.md)。

## 1. 设计定位与阅读说明

本设计处理南向托管路由反向依赖北向渠道实现的问题。先说明当前调用链和需要保持的行为，再给出装配层注入、南向绑定接口与兼容回退方案，最后定义验证与实施边界。实际实现和验证结果不在本文填写。

## 2. 背景、目标与范围

### 2.1 背景与问题

已核实的基线为 `9569c997c5afef7507d2072930d4e47434e5861b`。

- `southbound/orchestration/managed/router.py` 直接导入 `ChannelManager`、`ChannelType`，以及 Web 渠道模块的 `select_channel_snapshot`、`merge_channel_snapshots`。
- `ManagedRouter.set_channel_manager()` 查找 Web/TUI 通道并安装握手认证，然后订阅连接事件。
- `ManagedRouter` 自己保存渠道快照、已同步 sandbox、失败次数和配置代次，并使用北向选择/合并函数构造发往内置 AgentServer 的渠道配置。
- `channel_manager/web/channel_sync.py` 又导入南向客户端辅助函数。当前因此形成“南向托管路由依赖北向渠道实现，北向渠道同步依赖南向客户端”的跨层双向关系。

真实装配入口是 `ChannelMountPlan._ensure_preconditions(CLIENT_SUBSCRIBED)`。它保证 Web/TUI 先注册，再调用客户端的 `set_channel_manager()`。渠道同步同时出现在首次使用 sandbox、全局配置保存扇出和单渠道同步三条路径。

### 2.2 目标与关键场景

| 场景 / 触发条件 | 当前行为 | 目标行为 / 可观察变化 |
| --- | --- | --- |
| Web/TUI 已注册，准备开放协议入口 | 托管路由直接取得具体通道并安装认证、订阅 | 装配层完成认证与订阅绑定；托管路由只接收通用回调 |
| 内置 AgentServer 首次被使用 | 托管路由调用北向快照函数并发送渠道配置 | 托管路由使用装配时注入的快照函数，重试和代次规则不变 |
| 全局渠道配置保存 | 北向调度器调用客户端的 `sync_channel_config()` | 调用与结果不变；策略仍由北向定义，托管路由不导入其模块 |
| 第三方扩展客户端只实现旧 `set_channel_manager()` | 装配层直接调用旧入口 | 保留该回退路径，旧客户端行为不变 |
| 尚未绑定渠道能力就同步配置 | `ManagedRouter` 已具备完整内置能力 | 新接口明确视为同步未启用并返回 `False`，不借用隐式导入 |

### 2.3 本次范围与非目标

- 本次包含：`ManagedRouter` 的渠道相关依赖注入、应用层客户端绑定、ADX 适配器清理、连带测试与 `S_02_adx-managed-client` 的职责修订。
- 本次不包含：渠道配置内容的选择规则、AgentServer channel sync 协议、sandbox 生命周期、连接事件计数与延迟清理规则、握手认证实现或账户吊销语义。

## 3. 设计约束、假设与待决问题

- 已确认约束：`application` 可以依赖北向和南向装配接口；`southbound` 不依赖 `channel_manager` 的具体实现。扩展客户端兼容入口继续由装配层决定。
- 已确认约束：`S_02_adx-managed-client` 规定 `ManagedRouter` 管理实例、连接与请求；`D-20261210-1341-agentos-auth-revocation` 规定 Web/TUI 握手继续使用 IAM 认证，但当前“由 `set_channel_manager` 装配”的局部机制由本设计替代，撤销语义不变。
- 关键假设：仓库内只有 ADX/AgentOS 生产客户端使用 `ManagedRouter`，且应用装配层在监听开始和可选渠道注册前执行 `CLIENT_SUBSCRIBED`。若新增不经过该装配入口的托管客户端，它必须自行调用新的绑定接口或提供旧兼容入口。
- 待决问题：无影响目标方案的问题。是否批准方案由本次设计评审确认。

## 4. 总体方案与设计取舍

### 4.1 方案概览

应用装配层成为北向渠道实现与南向客户端之间的唯一桥接者。它为支持新能力的目标准备三样信息：连接事件订阅回调、交互通道握手认证动作和渠道快照选择/合并函数。目标只看到回调与注入函数，不看到 `ChannelManager` 或具体渠道类。

```mermaid
flowchart LR
    A[ChannelMountPlan] --> B[应用层客户端绑定]
    B -->|新能力| C[ManagedRouter.bind_channel_runtime]
    B -->|仅旧能力| D[扩展客户端 set_channel_manager]
    B --> E[Web/TUI set_handshake_auth]
    N[Web 渠道快照函数] --> B
    C --> F[连接事件与运行时生命周期]
    C --> G[渠道快照发送、重试与代次]
```

### 4.2 关键决策

#### D-01 由装配层选择新旧客户端绑定入口

- 选择与依据：在应用层检查目标是否实现 `bind_channel_runtime()`。存在时安装 Web/TUI 握手认证并传入通用订阅与快照函数；否则若存在旧 `set_channel_manager()`，原样调用。
- 代价与成立条件：应用层需要识别两个内部能力名。第三方客户端只要保留旧方法即可继续工作；若两者都未实现，绑定保持 no-op，与当前 `getattr` 行为一致。
- 实现体现：新增应用层绑定函数，`ChannelMountPlan` 调用它；`ManagedRouter` 和 ADX 子类不再实现旧方法。
- 相关候选：R-01、R-02。
- 确认依据：待本次设计确认。

#### D-02 南向只接收注入的快照函数，不拥有选择规则

- 选择与依据：北向继续拥有“哪些渠道字段应发给 AgentServer”的规则，装配层把现有选择/合并函数直接注入 `ManagedRouter.bind_channel_runtime()`。南向不新增策略值类型，也不为它新增模块（按 2026-12-25 检视意见“不新增文件”及实施选择修订）。
- 代价与成立条件：未绑定快照函数的托管客户端不执行渠道快照同步。应用装配在协议入口可用前完成绑定，因此默认生产路径不存在该窗口。
- 实现体现：`ManagedRouter` 不再直接导入 `ChannelManager` 和 Web 快照函数；首次同步和全局扇出只调用注入的选择/合并函数，现有代次、失败计数和发送结构保持不变。
- 相关候选：R-02。
- 确认依据：待本次设计确认。

#### D-03 保留连接事件状态在托管路由内

- 选择与依据：连接事件会增减用户连接数、取消延迟清理、触发预热并改变 sandbox 同步状态，这些状态与托管实例生命周期同址。只注入“如何订阅”，不把事件消费逻辑移回渠道层。
- 代价与成立条件：托管路由仍理解事件字段；它不认识产生事件的渠道类。事件契约变化会同时影响事件生产者和消费测试，这是现有跨边界协议。
- 实现体现：`bind_channel_runtime()` 接收一个订阅函数并注册现有事件处理器。连接预热沿用 `ChannelType.WEB.value` 和 `ChannelType.CLI.value`，不另写渠道字符串。
- 相关候选：R-01。
- 确认依据：待本次设计确认。

### 4.3 替代方案与排除理由

| 候选 / 关联决策 | 候选目的与关键差异 | 拒绝或暂缓原因 | 重新评估条件 |
| --- | --- | --- | --- |
| R-01 / D-01 保留 `set_channel_manager`，只删除类型导入 | 改动较小 | 仍让南向知道 Web/TUI 通道种类和握手设置方式，只是把静态依赖改成鸭子类型调用 | 只有兼容旧客户端的要求阻止新路径时，旧分支仍保留，但不作为默认路径 |
| R-02 / D-02 将快照函数移动到 `common` | 两个方向都能导入 | 把渠道协议策略放进无业务归属的公共层，扩大公共 API，且没有消除依赖语义 | 若出现多个完全独立领域都必须消费同一渠道快照协议时可重新评估 |
| R-03 由 `ManagedRouter` 保存 `ChannelManager` 抽象 Protocol | 可避免直接导入具体类 | Protocol 仍需定义 Web/TUI 取值、握手认证和订阅能力，南向仍承担北向装配决策 | 若多个托管传输都需相同北向能力而应用层无法统一注入时重新评估 |

## 5. 详细设计

### 5.1 模块责任与关键不变量

- `application`：识别客户端能力，安排认证、事件订阅和快照函数注入；决定旧客户端回退。这是唯一同时了解北向渠道和可选南向扩展客户端的装配位置。
- `channel_manager`：继续拥有 Web/TUI 握手认证写入接口、连接事件源和渠道快照选择规则；不感知具体是否由 `ManagedRouter` 消费。
- `southbound/orchestration/managed`：拥有实例、WS 连接、请求编排、连接计数、渠道快照的发送/重试/代次状态。快照规则通过绑定参数进入，不导入渠道实现。
- `extensions/adx`：继续提供 ADX 控制面和工作区能力，不再重复桥接渠道管理器。

不变量：

- Web/TUI 在协议入口可用前完成握手认证安装，且只安装到当前客户端提供的认证函数。
- 新路径不调用旧 `set_channel_manager()`；旧路径不额外重复安装认证或订阅。
- 渠道快照内容与原选择/合并函数一致；发送失败、五次初始失败上限、sandbox 清理和配置代次行为不变。
- 绑定前收到的原始 server config 可以保存；绑定后首次同步按注入函数读取，不需要重放回调。

### 5.2 关键类与函数设计

#### 5.2.1 关键类与接口

| 类 / 函数 / 所属模块 | 变更类型与可见范围 | 职责与边界 |
| --- | --- | --- |
| `ManagedRouter.bind_channel_runtime()` / `southbound/orchestration/managed` | 新增；内部能力 | 接收事件订阅函数和快照选择/合并函数；替换当前 `set_channel_manager()`；不新增策略类型 |
| `bind_channel_runtime()` / `application/channel_mount.py` | 新增；内部 | 在新能力与旧 `set_channel_manager()` 间选择，并安装交互通道握手认证；不新增应用层模块 |

目标绑定签名：

```python
def bind_channel_runtime(
    self,
    *,
    subscribe_events: Callable[[Callable[[Any], Awaitable[None]]], None],
    select_snapshot: Callable[[Any], dict[str, Any]],
    merge_snapshot: Callable[..., dict[str, Any]],
) -> None: ...
```

应用绑定函数按以下顺序执行：

1. 若客户端有可调用的 `bind_channel_runtime`，取得 `authenticate_http`，为已注册 Web/TUI 设置握手认证，再以 `channel_manager.subscribe_channel_events` 和现有选择/合并函数调用新接口。
2. 否则若客户端有旧 `set_channel_manager`，只调用旧接口，不在应用层重复设置认证。
3. 两者都不存在时保持 no-op，使不支持渠道绑定的客户端继续运行。

### 5.3 接口与消息契约

AgentServer 发送协议不变。仍使用 `ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC`，仍发送 `channels`；初次同步与全局扇出的字段、超时、决策和结果判断不变。变化只在快照规则从哪里取得。

兼容能力名：

| 能力 | 调用方 | 成功结果 | 缺失语义 |
| --- | --- | --- | --- |
| `bind_channel_runtime(...)` | 应用装配层 | 订阅已登记，快照函数可供后续同步使用 | 若旧方法存在则回退；否则不启用托管路由的渠道接管 |
| `set_channel_manager(...)` | 仅旧客户端回退 | 旧客户端自行完成其绑定 | `ManagedRouter` 不再实现；避免默认路径继续跨层 |

### 5.4 配置与能力控制

不增加配置键或环境变量。能力由对象是否实现内部绑定方法决定。快照函数只在一次进程生命周期内注入，不持久化。

### 5.5 数据模型与事实归属

| 数据 | 权威位置 | 说明 |
| --- | --- | --- |
| 完整 server config | 现有客户端配置状态 | 保持原状；托管路由只为运行时发送保留相关快照状态 |
| 渠道快照选择/合并规则 | `channel_manager.web.channel_sync` | 保持唯一权威；应用层绑定时直接引用这两个函数 |
| 已同步 sandbox、失败计数、代次 | `ManagedRouter` | 与托管实例生命周期同址，不迁出 |
| 事件订阅函数与快照函数 | `ManagedRouter` 绑定状态 | 只读回调配置；重复绑定按现有订阅语义登记，不新增配置来源 |

### 5.6 正常执行流程

1. Web/TUI 先注册；`CLIENT_SUBSCRIBED` 前置条件触发应用绑定函数。
2. 新客户端路径安装 Web/TUI 握手认证，并绑定连接事件订阅与快照函数。
3. AgentServer runtime 就绪后首次发送请求时，托管路由用已注入函数合并配置和上次快照，再发送渠道配置。
4. 配置保存后的北向调度仍调用 `sync_channel_config(channels)`；托管路由用注入函数选择并合并，再对就绪实例扇出。
5. sandbox 删除、配置代次变化和失败计数的清理规则保持当前实现。

### 5.7 异常、中断与重试处理

- 新绑定方法抛错时，应用挂载前置条件失败，沿用当前 `ChannelMountPlan` 的已挂载资源回滚路径；不得继续开放协议入口。
- 快照函数缺失时初次同步跳过，显式同步返回 `False`；不动态导入北向模块补救。
- 快照发送、超时和拒绝仍按现有路径记录失败并允许下一次请求重试；连续五次初次失败仍停止自动重试。全局扇出的代次校验、部分失败清理目标状态与成功时更新最后快照不变。
- 停止客户端和删除 sandbox 时仍清除对应同步标记；本次不改变并发锁或发送顺序。

### 5.8 并发与一致性

- 注入的快照函数是纯函数，可被多个 sandbox 并发调用。
- `ManagedRouter` 继续用配置代次识别在途旧扇出；绑定只写快照函数和订阅引用，不改变配置代次。
- 绑定发生在监听和可选渠道进入可服务状态前，因而不要求同步锁保护；不新增后台任务。

## 6. 影响面与实施设计

| 实施项 | 模块 / 文件或符号 | 修改内容 | 前置与验证 |
| --- | --- | --- | --- |
| I-01 | `application/channel_mount.py` 内的应用层绑定函数 | 在 `CLIENT_SUBSCRIBED` 调用能力选择；安装握手认证、订阅并注入快照函数 | 不新增应用层模块；对应绑定兼容测试 |
| I-02 | `southbound/orchestration/managed/router.py` | 保留 `ChannelType`，删除渠道管理器、快照函数的直接导入和旧 setter；新增绑定接口接收快照函数并供两条快照路径使用 | 不新增南向策略模块；I-01 可同时接线；渠道同步回归 |
| I-03 | `extensions/adx/router_client.py` | 删除 `ChannelManager` 导入和旧 setter override | 继承新能力；ADX 装配测试 |
| I-04 | 渠道同步、挂载、ADX 测试 | 注入快照函数、保留旧客户端回退、验证依赖守卫 | 所有行为场景 |

实施保持一个独立提交。编译和运行顺序为：先加入南向绑定接口，再由应用层切换，最后删除南向导入和 ADX override；任何中间提交都不得同时存在无声跳过同步的默认生产路径。

### 6.1 文档同步

- spec：修订 `S_02_adx-managed-client` 的职责与装配说明，写明应用绑定、南向快照函数注入和兼容回退；渠道同步协议不变。
- 架构 / 模块约定：在相关 MDC 中记录 `southbound` 不得导入具体 `channel_manager` 实现、北向快照规则必须由应用层注入。
- 开发计划：本项单提交实施，实施事实与验证证据写入对应 feature，不在设计中维护进度。
- 其他入口：无用户文档、配置说明或示例变化。

## 7. 兼容与迁移

- 影响对象：仓库内 `ManagedRouter`、ADX 子类和测试替身；仓库外若存在只实现旧 `set_channel_manager` 的扩展客户端，继续由应用层回退调用。
- 处理策略：默认托管客户端切换到新接口；旧客户端方法不删除调用链，但不让默认 `ManagedRouter` 继续承载跨层逻辑。
- 回退边界：代码可整体回退到旧 setter 实现；没有数据迁移、持久化格式或协议版本变化。

## 8. 验证设计与通过条件

| 验证 ID | 场景 / 前置状态与输入 | 操作或验证入口 | 预期结果 / 通过条件 | 验证层级 |
| --- | --- | --- | --- | --- |
| D-MRB-V-01 | 新能力客户端、Web/TUI 已注册 | 经 `ChannelMountPlan` 触发 `CLIENT_SUBSCRIBED` | Web/TUI 获得握手认证；新绑定收到订阅函数和快照函数；旧 setter 未调用 | 应用层单测 |
| D-MRB-V-02 | 仅实现旧 setter 的客户端 | 触发同一前置条件 | 只调用旧 setter，不重复安装认证 | 兼容单测 |
| D-MRB-V-03 | 未绑定或已绑定快照函数 | 调用首次同步与全局同步 | 未绑定不发包并返回 `False`；绑定后选择/合并结果、重试、失败上限与代次语义同基线 | `test_channel_sync` 行为测试 |
| D-MRB-V-04 | ADX 客户端经真实装配入口 | 执行客户端构造和 `AgentOSRouter` 绑定链 | 不再需要 ADX override；使用继承的新能力 | 扩展装配单测 |
| D-MRB-V-05 | 服务端关闭或连接事件到达 | 注入订阅回调并发送 connected/disconnected | 用户连接计数、预热和延迟清理行为不变 | 托管路由生命周期单测 |
| D-MRB-V-06 | 静态依赖检查 | AST 测试扫描托管路由 `router.py` | 从 `channel_manager` 仅导入 `base.ChannelType`；北向快照规则仅向下注入 | 仓库定向守卫 |

开发还必须运行挂载生命周期、ADX、渠道同步和装配契约的相关单测，并在依赖关系或同步状态变化时重跑对应场景。

## 9. 设计风险与已知限制

| 风险 / 触发条件 | 影响 | 应对 | 验证 |
| --- | --- | --- | --- |
| 第三方客户端同时实现新旧接口 | 可能重复订阅 | 规则规定新接口优先且不再调用旧接口 | D-MRB-V-01 |
| 绑定发生晚于首次请求 | 首次快照缺失 | 保持 `CLIENT_SUBSCRIBED` 在监听和可选渠道启动前的顺序约束 | 挂载顺序测试 |
| 注入的快照函数改变选择字段 | AgentServer 收不到应有配置 | 应用层继续直接复用现有北向函数，不在南向重写规则 | D-MRB-V-03 |

已知限制：本设计不定义第三方扩展作者的公开 SDK；新接口先作为仓库内可检测能力，旧入口继续承担跨版本兼容。

## 10. 按日期记录的评审与设计修订

| 日期 | 评审人 / 确认方 | 主题 | 结论 | 修改与依据 |
| --- | --- | --- | --- | --- |
| 2026-12-25 | mingo007（用户） | 初始方案 | 批准进入 `jw-dev` | 确认采用应用层绑定与南向策略注入方案，开始实施 |
| 2026-12-25 | mingo007（用户） | PR !1311 检视意见 | 两个新增模块都不保留 | 应用层绑定函数并入既有 `application/channel_mount.py`，删除 `channel_client_binding.py`；删除 `channel_snapshot.py`。去掉 `ChannelSnapshotPolicy`、改为 `ManagedRouter.bind_channel_runtime()` 直接接收选择/合并函数是实施选择，理由是应用层装配不必为注入规则再导入南向类型；检视意见只约束不新增文件。据此修订 D-02、5.1、5.2、5.3、5.4 与 I-01/I-02；实施与验证事实记录在对应 feature |
| 2026-12-25 | mingo007（用户） | PR !1311 连接预热检视 | 保留原预热名单 | 渠道事件值沿用共享枚举；依赖检查仍禁止直接导入渠道管理器和快照实现。 |

## 11. 参考与交接

- 关联规约：[ADX 托管客户端规约](../../../specs/southbound/S_02_adx-managed-client.md)、[账户吊销订阅设计](../../active/D-20261210-1341-agentos-auth-revocation/design.md)。
- 开发交接：目标、接口、兼容分支和 D-MRB-V-01 至 V-06 已定义；尚未批准，不进入实现。
- 关联实施归档：尚无。
