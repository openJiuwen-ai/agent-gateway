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

## 2026-12-29 停止期间及停止后的预热请求

补充原有任务归属决定。只取消当时可见的任务不足以阻止配置重载或渠道回调再次登记工作，
且客户端若处理取消后正常返回，周期循环还会继续。见[故障记录](../bugfix/application/B_20261229_1833_prewarm-stop-admission.md)。

`AgentPrewarmSync.stop()` 在让出事件循环前登记一次共享清理，取消本批任务。`schedule()` 在清理期间及之后
不再接收工作。周期循环也据此退出。取消单个等待者不取消清理，重复停止可以继续等待。只有清理完成后的
显式 `start()` 会重新接收请求。任务集合可能先于清理完成而变空，因此不以集合为空判断能否重启。
首次周期启动前仍可接收配置保存，原开关、渠道过滤、请求格式和宿主顺序不变。同步中英文单进程开发说明。

Windows、Python 3.14.0、pytest 9.1.1，基线 `69a7830fe` 与本次候选。Runtime Foundation `a359e1eac`、
E2A `3d70ab8a9` 与锁文件一致；agent-core `4b98e7482`、security-mask `ea2aea1b2` 与锁定的
`386ec4188`、`40cc6de26` 不同。未修改告警过滤规则。

| 验证入口 | 实际结果 |
| --- | --- |
| `test_application_assembly_contract.py::TestAgentPrewarmSync`，两侧执行同一组测试，核对加载路径 | 基线 7 通过、3 失败；候选 10 通过。覆盖迟到回调、清理过程中重启、等待者取消、显式重启和客户端捕获取消后返回 |
| 真实 `ConfigSavedEffectCoordinator` 与预热同步器、替身客户端，先阻塞重载，停止同步器再放行重载，等 3.25 秒 | 两侧均发 `agent.reload_config`，基线再发一次 `agent.prewarm.sync`，候选不再发送 |
| 冷启动 `pytest --no-cov`，装配、保存副作用、旧版保存 worker、部署模式、停机、可选渠道及 `test_gateway_lifecycle_trace.py` | 基线 195 通过、候选 198 通过；均有 11 项因 `dingtalk-stream 0.24.3` 的 `stream.py:195` 在 `finally` 中返回而导入失败。常规缓存环境单独运行 `test_optional_channels_lifecycle.py`，两侧各 101 通过 |
| `JIUWENSWARM_AGENT_PREWARM=1`，`st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py` | 候选 1 通过，真实 Gateway 进程和本机 AgentServer 替身，核对阶段顺序和退出码 |
| `scripts/check_no_jiuwenswarm_import.py --include-tests` | 两侧同样 6 处：Web `workspace.py` 五处反向依赖、`test_channel_manager_file_fanout.py` 一处解析错误 |

未跑全仓或外部 AgentServer、IM 服务。客户端始终不返回时仍可能阻塞停止；本次不改变等待时限。
如变更配置重载顺序、开关、周期或客户端取消语义，需重验上述场景。
