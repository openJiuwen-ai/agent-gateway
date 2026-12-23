---
id: F_20261223_1715_channel-config-dispatch
title: 可选渠道按构建器登记顺序应用配置
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: 复用现有私有登记表，不改变配置、生命周期或渠道接口。
---

# 可选渠道按构建器登记顺序应用配置

## 决策

2026-12-23，基于 `24238b728`。本项只处理 `ChannelManager` 已安装的配置回调，
不替代 `F_20261221_1052_channel-mount-declarations` 的挂载声明或改变初始配置调度。
`OptionalChannels` 原来分别维护构建器、锁和执行分支。现在按原执行顺序登记 12 个构建器，
据此预建锁并逐族应用变更，WeLink 仍在原位置单独协调 reader，Web Proxy 不使用构建器，最后处理。
变更检测顺序与执行顺序不同（如钉钉和 WeLink），不直接遍历检测结果或借用渠道目录顺序。
不改变异常传播、强制重启和预热时机，无专属 spec 变化。

## 验证与限制

Windows、Python 3.14.0，按固定版本加载 core `c08d6f8a` 与 protocol `3d70ab8a`。
`pytest -q --no-cov -o log_cli=false` 运行 `tests/unit_tests/gateway/` 下的
`test_optional_channels_lifecycle.py`、`test_channel_catalog_coverage.py`、`test_channel_runtime.py`
和 `test_channel_catalog.py`，基线 124 通过、1 失败，候选 125 通过、1 失败。新增用例在原实现上也通过，
从 `set_config` 逆序传入配置，检查检测顺序、应用顺序、两种强制重启、专用分支及预热调用。

两版均仅 `test_dingtalk_sdk_start_failure_marks_runtime_failed` 失败：任务已结束时状态仍为 `RUNNING`。
基线单跑复现。额外在两版进程内以同一用例等待后注册的完成回调（替代仅等待 `task.done()`），
均观测到 `FAILED` 和 `sdk boom`。未修改既有测试或启动状态回调。未运行全仓或真实 IM 服务；
新增登记项时须复查两套顺序及专属处理。
