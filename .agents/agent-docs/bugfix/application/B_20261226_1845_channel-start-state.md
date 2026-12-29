---
id: B_20261226_1845_channel-start-state
title: 可选渠道启动任务完成时运行记录仍显示运行中，或迟到回调覆盖停止状态
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: 修正 application 内自监听渠道启动任务的状态写入时点，沿用现有生命周期状态、停机流程和异常通知。
---

# 可选渠道启动任务与卸载的状态竞争

2026-12-26，Refs #121。适用于 `OptionalChannels` 管理的自监听启动任务。
挂载模型见 [统一启动期通道挂载模型](../../features/F_20261221_1052_channel-mount-declarations.md)。
[ChannelManager 回调收尾记录](../../features/F_20261225_1226_channel-manager-background-task-ownership.md)
中已观察到钉钉 SDK 启动失败用例报错，根因在应用层启动任务，与入站回调无关。

## 现象与根因

`_run_channel` 开始运行时设置 `RUNNING`，但由另一个事件循环回调 `_on_start_done` 判断结果。
任务已完成而回调尚未运行时，调用方仍会看到 `RUNNING`，即使启动已经抛错或未运行就返回。
配置重载允许后台等待旧任务取消，旧任务如果捕获取消后才返回或抛错，回调还会把已卸载记录的
`STOPPED` 改成 `RUNNING` 或 `FAILED`。复现的是旧记录被改写，未观察到新实例被覆盖。

## 决策

`_run_channel` 在任务结束前完成状态判断。只在仍为 `RUNNING` 时写失败和原因；
`STOPPING` 和 `STOPPED` 由停止流程维护。正常建立保活任务的渠道仍为运行中，
取消原样传播，启动异常仍由任务上抛。完成回调只接收渠道 ID 和任务，取走异常并通知
SSH / A2A 失败钩子。等待额外的事件循环轮次无法防止卸载后的回写，而把钩子移入
任务会改变异步通知时机并可能掩盖原异常。

## 复现与验证

Windows、Python 3.14、`PYTHONUTF8=1`，`python -m pytest --no-cov -q -o log_cli=false`：

- `tests/unit_tests/gateway/` 下的 `test_optional_channels_lifecycle.py`、`test_channel_runtime.py`、
  `test_application_assembly_contract.py`、`test_channel_catalog.py`、`test_channel_manager_config.py`：
  基线 `0aca99c8d` 为 184 通过、1 失败（`test_dingtalk_sdk_start_failure_marks_runtime_failed`），
  候选含新增 6 个用例共 191 通过。默认 GBK 环境下另有两个基线装配子进程解码失败。
- `test_start_task_publishes_state_before_completion_callbacks` 通过事件唤醒观察者，在完成回调前
  检查任务结果与运行记录，再单独检查失败通知。`test_background_start_completion_cannot_overwrite_stopped_runtime`
  让任务在卸载后才完成，检查停止状态、注销和清理次数。两组都覆盖异常、未运行返回和保活返回；
  同一组新增用例在原实现上 5 失败、1 通过。
- `st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py` 在基线与候选各 1 通过，
  网关子进程的 10 个启停事件顺序一致。使用替身 AgentServer，未连接真实渠道账号。

调整启动任务、后台取消或失败钩子时重跑上述场景。自定义 `on_start` 和共享监听不走该任务。
