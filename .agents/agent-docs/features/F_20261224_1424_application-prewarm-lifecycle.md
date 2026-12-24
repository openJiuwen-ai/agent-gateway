---
id: F_20261224_1424_application-prewarm-lifecycle
title: 单进程宿主的渠道预热同步任务归属
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/single.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
designs: []
design_note: 仅收拢 application 内已有的预热任务和请求构造，保留回调、启停阶段和南向契约。
---

# 单进程宿主的渠道预热同步任务归属

2026-12-24，基于 `f8435ec26`，Refs #121。

## 决策与边界

原先 `run_single` 的三个闭包、周期任务启动和 `finally` 共同管理渠道预热。现在每次运行创建一个
`AgentPrewarmSync`，由它持有防抖和周期任务、读取实时渠道、构造 `agent.prewarm.sync` 请求并处理失败。
宿主仍决定启动和停止阶段，向配置保存工厂和 `OptionalChannels` 传入同一实例的 `schedule`。
这样修改预热调度或取消规则时，无需同时修改服务装配与主流程的清理分支。

Web 就绪后就可能触发保存，早于周期任务启动。同步器在装配 Web 前创建，安装可选渠道后才启动周期任务；
停止配置任务后、停止 A2A 前，依次取消并等待当前防抖任务和周期任务。`single` 保留开关和排除名单的
兼容导出。开关默认关闭；发送时复查开关，按 `ChannelManager.enabled_channels` 去重排序，排除 ACP 和 A2A。

不把预热交给某一个触发源：[渠道配置分发](F_20261223_1715_channel-config-dispatch.md) 的时机不变，
配置保存仍由 `ConfigSavedEffectCoordinator` 协调。Web 项目创建、移除和恢复使用即时请求及 `web` 渠道，
不合并到宿主的防抖任务。中英文 `gateway-single-baseline.md` 已同步，无专属 spec 或公开契约变化。

## 首版验证与限制（`4095f3fc4`）

Windows，仓库 `.venv` Python 3.14.0，`PYTHONPATH` 优先加载当前工作树、agent-core `c08d6f8a`
和 agent-protocol `3d70ab8a`。使用 `python -m pytest -q --no-cov -o log_cli=false`：

- 基线实现和候选各通过 `test_agent_prewarm_sync.py` 的 5 项测试。通过 `run_single` 检查禁用、跨来源防抖、
  发送时的渠道快照、周期任务遇到异常或拒绝后继续、TUI 装配失败时取消在途请求和协议启动失败后的停机顺序。
  周期测试以受控计时替代实际等待 60 秒。
- 候选在 `tests/unit_tests/gateway/` 运行上述用例及 `test_application_assembly_contract.py`、
  `test_config_saved_effects.py`、`test_config_save_legacy_worker.py`、`test_deployment_profile.py`、
  `test_app_gateway_acp.py`、`test_gateway_shutdown_contract.py`、`test_gateway_main_contract.py`、
  `test_optional_channels_lifecycle.py`，239 通过、2 失败。两项失败在干净基线与候选单独复跑均重现：
  `test_gateway_main_contract.py:396` 锁记录 PID 与子进程 PID 不同；`test_optional_channels_lifecycle.py:1752`
  钉钉启动任务抛错后断言时仍为 `RUNNING`。两者均未进入本次预热逻辑。
- `tests/integration/gateway/test_gateway_lifecycle_trace.py` 3 项通过。启用 `JIUWENSWARM_AGENT_PREWARM=1`
  运行 `st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py`，1 项通过。另以相同开关和默认模板
  分别启动两版 Gateway 进程，检查 `StubAgentServer.requests`，首个预热请求均为非流式、空渠道，
  `enabled_channels` 均为 `['tui', 'web']`。
- `scripts/check_no_jiuwenswarm_import.py --include-tests` 按干净基线对照新增 0 处，存量为 6 处导入和
  1 处测试解析报错。未跑全仓、外部 AgentServer 或真实 IM 服务；本地替身不验证 AgentServer 的实际预热效果。

## !1278 检视修订

`AgentPrewarmSync` 仅由 `run_single` 创建和停止，按检视意见将它移入现有 `application/single.py`，
直接使用同模块的开关函数和排除名单，不再通过构造参数传递。任务仍由每次运行的实例持有。
5 项用例移入 `test_application_assembly_contract.py::TestAgentPrewarmSync`，保留 `run_single` 入口。

在上述 Windows 环境复验本次修订：装配、配置保存、旧版保存 worker、部署模式、ACP 和停机的 6 个单测文件
共 147 项通过；另跑可选渠道配置回调及单进程启停顺序 4 项通过。生命周期集成测试 3 项通过，
开启预热的可选渠道进程测试 1 项通过。本轮未重跑首版记录的两项基线失败、独立请求对照或全仓测试。

## !1278 同步渠道挂载流程

`develop@bdf0eabe7` 已引入 `ChannelMountPlan` 和同名的 `AgentPrewarmSync`。沿用主线的唯一同步器、
请求构造、启停顺序和停止后清空任务引用的逻辑。保留本分支对重复启动的保护、延迟同步方法和类型标注。
装配用例通过 `ChannelSpec` 和实际挂载流程验证预热回调；新增重复启动、停止后重新启动的回归用例。

上述 Windows 环境下，装配等 6 个单测文件及可选渠道配置和启停顺序共 156 项通过，生命周期集成测试
3 项通过，开启预热的可选渠道进程测试 1 项通过。未运行全仓或连接外部 AgentServer。
