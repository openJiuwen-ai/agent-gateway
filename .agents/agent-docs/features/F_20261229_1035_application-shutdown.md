---
id: F_20261229_1035_application-shutdown
title: 单进程 Gateway 停机故障隔离
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files:
  - agent_gateway/application/_shutdown.py
  - agent_gateway/application/connection.py
  - agent_gateway/application/optional_channels.py
  - agent_gateway/application/services.py
  - agent_gateway/application/single.py
  - tests/unit_tests/gateway/test_application_shutdown.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - docs/zh/development/gateway-single-baseline.md
  - docs/en/development/gateway-single-baseline.md
  - docs/zh/reference/cli-and-environment.md
  - docs/en/reference/cli-and-environment.md
designs: [D-20261229-1014-application-shutdown]
---

# 单进程 Gateway 停机故障隔离

2026-12-29，依据 [D-20261229-1014-application-shutdown](../designs/active/D-20261229-1014-application-shutdown/design.md)
新增[应用停机规约](../specs/application/S_01_application-shutdown.md)。
这是服务图交接后的独立决定，保留[渠道挂载](F_20261221_1052_channel-mount-declarations.md)、
[预热任务](F_20261224_1424_application-prewarm-lifecycle.md)及装配失败回滚各自的顺序。
原故障与取消交错见[故障记录](../bugfix/application/B_20261229_1035_application-shutdown.md)。

## 实施与取舍

- D-01：`run_single` 从服务图返回即接手，`GatewayServices.stop` 只管图内资源。
  两层各声明有序步骤，延迟到执行时才查找组件。同步重置与异步停止都在隔离范围内。
  不并发拆除相互依赖的资源，不把可容忍的停止错误升级为关键错误。
- D-02：`run_shutdown` 为每层保留一个清理任务，重复取消时继续等待同一任务。仅调用一次
  `shield` 会让等待方提前退出。宿主显式传入正在传播的异常并保留原抛出路径，避免从外围异常上下文猜测。
  两个事件等待任务由创建它们的等待函数回收，回收时的调用方取消不能取代已选定的服务失败。
- D-03：等待返回后、第一次清理等待前记下已获准重启时的协议异常。回收时按异常身份判断，
  不豁免稍后才发生的故障。回调前再检查退出事件。正常请求及逐帧转发不经过停机执行器。

与确认方案无目标偏差。已同步中英文单进程边界和 CLI 退出说明，未修改信号处理、协议实现或存储接口。

2026-12-30 对齐主仓新增的 [Redis 生命周期](../specs/application/S_01_redis-service-lifetime.md)：
服务图在依赖方全部尝试停止后调用装配方登记的关闭动作，沿用实例归属判断与普通错误容忍策略。
客户端断开失败时仍拆卸存储并等待后台任务，再关闭 Redis，保留最先发生的断开错误。

## 验证

Windows，Python 3.14.0，pytest 9.1.1，Runtime Foundation `a359e1eacacd7de75f229040c43ddc59d006e266`。
2026-12-29 以 `python -m pytest --no-cov -q -o log_cli=false` 执行。各行有重复用例，不相加。

| 候选 / 范围 | 执行与结果 |
| --- | --- |
| `cebfad786` 对照 | 下述原有 366 项中 365 项通过，Web 监听握手超时一项，单独复跑通过。新增首批 19 项在原实现上 14 项失败；加入修复和两项事件等待回归后，候选 387 项通过。 |
| `67b23aea8` 加本项，V-01 至 V-12 | 366 项加 `test_application_shutdown.py` 22 项和 `test_agent_client.py::test_queued_pushes_survive_cancelled_predecessor_in_wire_order`，389 项通过。真实装配和宿主入口配合局部替身，核对顺序、任务终态、异常身份与原始帧、日志、重启次数；包含配置清理期间协议任务新失败。 |
| 扩展和进程，同候选 | `tests/unit_tests/gateway/extensions_v2/test_gateway_extension_runtime_lifecycle.py` 8 项及 `st_test/testcases_gateway/` 的 `test_gateway_optional_channels_lifecycle.py`、`test_gateway_single_lifecycle.py` 3 项通过。真实子进程接 StubAgentServer，验证停机阶段、同工作区再启动和拒绝重复进程。 |
| 吊销装配，同候选 | `tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py` 冷编译时在干净基线和候选均因 `auth_revocation/service.py:374` 的 `finally` 内 `return` 告警升级而收集失败。已有字节码可能掩盖此问题。仅加 `-W "ignore:'return' in a 'finally' block:SyntaxWarning"` 诊断运行，吊销和本项停机用例合计 44 项通过。 |
| 依赖边界，同候选 | `scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧均报既有 6 处（workspace 反向导入 5 处、`test_channel_manager_file_fanout.py` 解析错误 1 处），未新增。 |
| `c958d3aaa` 加本项 | 主仓更新 Web Git 监听后，复跑应用停机、`test_git_diff_watcher_cleanup.py`、停机契约与生命周期追踪，35 项通过。 |
| `00c8b27fe` 加本项，2026-12-30 | 主仓 Redis 装配原断言预期断开失败后跳过存储清理，7 项中仅此项不符。改为验证测试兜底前任务已结束、存储先拆再关闭 Redis；补验重复取消只关闭一次、普通关闭失败不否决重启。停机、装配、可选渠道、停机契约、启动生命周期与集成追踪共 211 项通过。 |

原有 366 项来自 `tests/unit_tests/gateway/` 下 `test_` 前缀的 `application_assembly_contract`、
`optional_channels_lifecycle`、`deployment_profile`、`app_gateway_acp`、`gateway_shutdown_contract`、
`startup_lifecycle`、`config_saved_effects`、`gateway_listener_lifecycle`、`gateway_telemetry` 文件及
`tests/integration/gateway/test_gateway_lifecycle_trace.py`。

## 范围与遗留

已核对服务图交接、宿主与服务两层停止、事件等待和重启回调的调用链。验证支持逐步尝试及退出裁决，
不保证失败组件已完成内部释放。重复取消会等待剩余步骤，没有全局停机时限。
未联调真实 AgentServer、IM、生产数据库、etcd 或 Unix 退出信号。组件改为依赖特定任务身份、
启动交接或重启裁决变化时，需重验两层取消、部分启动和进程用例。

## 2026-12-31 Web 启动交接前的回滚

补齐 D-02 在 Web 部分启动时的实现。就绪检查和 `start_web_core` 分别复用 `run_shutdown`
保护各自持有的任务，`OptionalChannels` 在自定义启动被取消时沿用原有精确注销逻辑。
保留[挂载模型](F_20261221_1052_channel-mount-declarations.md)的分工：
监听未交接时不由宿主兜底再停一次。成功时已读取就绪任务结果，不再为它额外创建等待。
不改变派发顺序、重启决定或转发路径。复现、取舍与验证见[故障记录](../bugfix/application/B_20261231_0854_web-start-rollback.md)。
