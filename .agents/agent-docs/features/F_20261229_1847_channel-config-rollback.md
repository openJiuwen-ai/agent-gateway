---
id: F_20261229_1847_channel-config-rollback
title: 渠道管理器按写入范围回滚配置
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/channel_manager.py, tests/unit_tests/gateway/test_channel_manager_config.py, tests/unit_tests/gateway/test_optional_channels_lifecycle.py]
designs: [D-20261229-1840-channel-config-rollback]
---

# 渠道管理器按写入范围回滚配置

## 归属与决策

2026-12-29，Refs #121。依据[设计](../designs/active/D-20261229-1840-channel-config-rollback/design.md)
处理[保存失败覆盖并发写入](../bugfix/channel_manager/B_20261229_1847_channel-config-rollback.md)。
这是管理器内存写入的新决定，不替代[挂载声明与启动重试](F_20261221_1052_channel-mount-declarations.md)。
当前保证见[规约](../specs/channel_manager/S_02_channel-config-rollback.md)，同步中英文单进程开发说明及中文 Web API 参考。

原来两个回调入口各自恢复整份快照。现在两者共用发布和收尾逻辑，按渠道记录每次覆盖的前值。
后写成功或同步提交后，旧回调不再有权修改该段。前写先失败时，直接后继接管前值。
用记录身份而非配置内容区分等值写入。仅比较版本无法跳过连续失败的值，全局锁又会阻塞无关渠道和嵌套写入。
没有更改回调、重启、SDK 装配或持久化接口，无设计偏差。

新增记录数取决于等待中的配置写入涉及的段数；查找只遍历同段未决记录。失败时浅复制当前配置。
没有新增锁、网络调用、消息分发或逐帧工作。没有做性能压测。

## 验证范围与结果

Windows，Python 3.14.0、pytest 9.1.1。基线 `69a7830fe` 与本次候选使用相同环境、各自源码优先。
Runtime Foundation `a359e1eac`、E2A `3d70ab8a9` 与锁文件一致；agent-core `4b98e7482`、
security-mask `ea2aea1b2` 与锁定的 `386ec4188`、`40cc6de26` 不同。

| 验证 | 入口、条件与实际结果 |
| --- | --- |
| V1 至 V3 | `pytest --no-cov` 运行 `test_channel_manager_config.py` 和 `test_optional_channels_lifecycle.py::test_failed_channel_save_does_not_drop_another_active_channel`。同一套用例基线 6 通过、8 失败，候选 14 通过。基线用 `--import-mode=importlib` 并核对管理器、装配模块路径。真实可选渠道回调配合阻塞的 Discord 工厂及 Telegram 替身，后续修改 Slack 不会停止 Telegram。 |
| V1 Web | `test_app_web_handlers._bind` 注册真实处理器与管理器，替换写盘、缓存清理和同步调度。先阻塞 Discord 保存回调，完成 Telegram 保存，再让 Discord 失败。两侧均仅为 Telegram 调用一次写盘和一次调度，Discord 返回 `INTERNAL_ERROR`；`channel.telegram.get_conf` 基线为空，候选保留 `enabled=True`。 |
| V2、V3 交错 | 候选独立枚举三次写入：各选局部 A、局部 B、整体仅含 A、整体为空之一，全部发布后按 6 种次序及 8 种成功/失败组合放行。每步按发布顺序重放未拒绝的输入，对照两个渠道的 `get_conf_section`，结束检查无待定记录。3,072 组、9,216 次状态核对均通过。 |
| V4 | `pytest --no-cov`：`tests/unit_tests/gateway/` 下 `test_channel_manager_{config,background_tasks,app_routing}`、`test_optional_channels_lifecycle`、`test_channel_config_yaml`、`test_channel_catalog_coverage`、`test_channel_runtime`、`test_channel_runtime_binding`、`test_persistent_bindings`、`test_persistent_web_bindings`、`test_app_web_handlers` 及 `tests/unit_tests/config/channel/test_channel_config_edits.py`。候选 591 通过，基线 581 通过；双方仅 `test_only_matching_original_session_file_can_be_delivered` 创建目录符号链接报 `WinError 1314`。 |
| V4 依赖守卫 | `scripts/check_no_jiuwenswarm_import.py --include-tests` 双方同样 6 项：`workspace.py` 五处反向依赖及 `test_channel_manager_file_fanout.py` 一处解析错误。 |

未运行全仓或外部 AgentServer、IM 服务。回调若改变先归一化再等待的时序，或新增直接写快照的入口，
须重验并发和实例回归。符号链接场景须在具备创建权限的环境复验。
