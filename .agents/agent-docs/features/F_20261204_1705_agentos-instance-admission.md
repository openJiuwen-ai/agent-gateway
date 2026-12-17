---
id: F_20261204_1705_agentos-instance-admission
title: AgentOS 单节点实例生命周期准入
type: F
author: ruiqiang2
author_email: renruiqiang@huawei.com
modules: [southbound/orchestration]
files:
  - agent_gateway/southbound/orchestration/agent_manager.py
  - agent_gateway/southbound/orchestration/managed_router.py
  - tests/unit_tests/extensions/test_agentos_agent_manager.py
  - tests/unit_tests/extensions/test_adx_router.py
designs: [D-20261204-1625-agentos-instance-admission]
---

# AgentOS 单节点实例生命周期准入实施与决策归档

## 关联依据

- 设计：D-20261204-1625-agentos-instance-admission（`.agents/agent-docs/designs/active/D-20261204-1625-agentos-instance-admission/design.md`）。
- spec：S_01_agentos-instance-admission，定义 Gateway 进程内逻辑 Agent key 计数及生命周期拒绝。
- 日期：2026-12-04。
- 基线：PR 571 head `819849ea7b96d5e360875a5511e53abff7515f5c`。
- 实际范围：新 key 创建前限额判定、创建中占位计数、降低上限时不清退旧 Agent；不改配置获取、校验、默认值、传递或观测。

## 决策归属与关系

将已确认设计落地，无其他同主题 feature 或 spec 需要续写。PR 571 的配置传递继续有效，本次仅开始消费现有客户端只读值。

## 上下文与跨边界影响

已证实：AgentOS 扩展调用 `AdxRouterClient`，共享 `ManagedRouter`，AgentOS Router 的 `AgentManager.get_or_create_agent()` 是聊天创建及同 key 复用入口；现有配置已在 ManagedRouter 可读。该 manager 也是 Gateway 进程内创建 key 的运行时权威表。基线未找到独立 ADX 扩展的注册入口；本次直接在共享 `ManagedRouter` 消费现有值，不新增模式开关。

## 实际实现与开发决策

`AgentManager` 添加可选的同步限额读取 callback，由 `ManagedRouter` 绑定到其只读 `max_instances_per_node` 属性。该值每个新 key 在锁内重新读取。已有 key 先行处理，因此复用或等待不增加配额；新 key 的计数、正数限额判定和 `CREATING` 插入共享运行时锁。超限抛出 `AgentInstanceLimitExceeded`（`AgentPreCreateError` 子类），错误标识为 `AGENT_INSTANCE_LIMIT_REACHED`；拒绝发生在占位和 creator 之前，现有预创建错误恢复路径不会留下 FAILED key。

按设计计数 `_runtimes` 中的逻辑 key，含 CREATING、READY 与保留的 FAILED。0 不限。调低上限不影响已有实例或在途创建；正常移除 key 后释放名额。利用 AgentOS 扩展已复用 `AdxRouterClient` 的事实，测试从真实请求处理链进入并用替身 ADX HTTP 控制面独立断言实际 POST 次数，没有重复改配置装配或加入模式开关。

## 与设计的偏差

实现确认了因 PR 571 中 AgentOS 客户端由 ADX 类承载而修订的设计边界：不重复传配置、不另加开关；在共享 Manager 锁内绑定既有 ManagedRouter 值。其余按设计执行。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 / 记录链接 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-04；AgentManager、AgentOS ADX 路由与限额现有测试、ADX 生命周期恢复、AgentOS Router 回归 | PR !571 head + 当前 worktree；macOS，Python 3.13.14、pytest 9.1.1、本仓 `.venv` 依赖 | `PYTHONPATH=. ../../../.venv/bin/python -m pytest -q --no-cov -o log_cli=false tests/unit_tests/extensions/{test_agentos_agent_manager,test_adx_router,test_agentos_router,test_agentos_router_max_instances,test_adx_router_recovery}.py -k 'not test_web_moa_status_routes_to_authenticated_user_runtime'` | 300 passed，1 deselected；覆盖现存同 key 复用、限额拒绝、新 CREATING 占位原子计数、降限不清除实例、释放后再准入、升限后再创建、配置值 0 不限、AgentOS 请求路由的 ADX create 调用次数与拒绝输出。 | 未运行被排除用例；原因见下文基线复核。未对真实 AgentOS/ADX 服务、重启后远端存量重建做联调。 |
| 2026-12-07；移到已含 PR 571 配置的 develop 基线后复验 | 重放后的候选 commit `1aaa5802a`，macOS，Python 3.13.14、pytest 9.1.1 | 同上，并排除同一个本地依赖不匹配用例 | 305 passed，1 deselected。 | 仍未实测真实 AgentOS/ADX 服务。 |

### 可见行为、副作用与证据有效范围

新增路由集成测试实际调用 `send_request()`，先成功创建一个 Agent，再观察新用户因上限而收到含 `AGENT_INSTANCE_LIMIT_REACHED` 的失败响应，且 fake ADX server 的 POST create 总数不增长；再次访问原用户仍可复用。该结果证明本地请求到替身控制面的行为，不证明真实 ADX 环境或部署 API 错误映射以外的客户端效果。

定向测试基于 head `819849ea7b96d5e360875a5511e53abff7515f5c` 加本地差异。若创建链路、Manager key 字段、ManagedRouter 配置值或 AgentOS 装配变化，应重跑相应回归；若更新依赖，应重验 PackageInstallOutcome 用例。

## 验证结论

- 已证明范围：进程内不同逻辑 Agent key 的 AgentOS 请求采用同步、原子、可重试的准入；满额拒绝不调用后端 create；限额变化只影响新 key，不清除既有 key；通过请求路径测试验证 AgentOS 当前 ADX 控制面调用。
- 未覆盖：真实服务环境、跨 Gateway/跨进程协调、未恢复或未跟踪的远端实例计数、物理 ADX 沙箱精确数量、ETCD 动态读取机制及观测审计。按本次范围排除。
- 可支持的交付判断：已满足确认的生命周期范围及测试条件，未宣称满足原始大需求中的配置管理、默认 50、[1,100] 校验、动态 ETCD 和观测要求。

### 覆盖与资料同步

已盘点并理解 PR 571 的 AgentOS 扩展 → `AdxRouterClient` → `ManagedRouter` → `AgentManager` 创建入口，以及删除经同一 manager 状态表释放 key 的行为；已检视锁内复用/占位边界；已执行 300 个定向行为测试。新增南向生命周期规约；未修改用户配置文档（配置语义/所有权不变）。单测证据不覆盖真实 ADX API 和其他进程。

## CI 回归修复（2026-12-07）

!585 首轮 CI 的 UT 报告只有一条失败：`test_delete_records_swallowed_failure_and_preserves_parent` 使用只实现查询与删除的 `SimpleNamespace` 充当 `AgentManager`，无法满足路由初始化时新增的限额绑定接口。本地复现同一 `AttributeError`。改用真实 `AgentManager`，仅替换本用例所需的查询和删除方法；保留原追踪断言，不修改生产限额逻辑。

本地复跑清理追踪和 AgentOS/ADX 生命周期相关用例：329 通过、1 项因上述已知本地依赖问题排除。远端 CI 待复验。

## 已知遗留

| 遗留项 | 未处理原因 / 性质 | 影响与现有处置 | 后续入口 / 条件及所需验证 |
| --- | --- | --- | --- |
| 本地 Agent key 计数不等于真实物理 sandbox 数 | 按用户确认选择逻辑 Agent key 口径；共享 session key 可能对应一个沙箱；远端状态可能未被本进程跟踪 | 配额保证仅是当前 Gateway 的逻辑运行时记录上限；不代表集群或 ADX 节点物理实例库存 | 若产品要求精确物理 sandbox 上限，需设计配额预留、确认删除释放、远端恢复与多进程一致性，再单独评审 |
| 1 个既有 AgentOS Router 用例受本地依赖不匹配阻断 | 本次 Python 环境的 openjiuwen 包不包含源码所需符号 | 基线复现相同错误；其余目标回归通过 | 用与仓库 pinned rev 相匹配的环境重新运行 `test_web_moa_status_routes_to_authenticated_user_runtime` |
