---
id: B_20261230_2100_channel-unmount-drain
title: 热更新取消中断实例卸载并阻止同配置重试
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: 在 application 内恢复挂载模型的实例清理和配置差异应用，不改变渠道配置发布、回滚或协议契约。
---

# 可选渠道卸载期间取消配置保存

2026-12-30，Refs #121。续写[统一挂载模型](../../features/F_20261221_1052_channel-mount-declarations.md)。

## 现象与根因

在 `ChannelManager.set_conf` 替换 Telegram 配置时，用事件让旧实例停在 `stop()`，取消保存。
`_stop_runtime` 已移走运行记录，调用方取消却能中断停止并跳过注销。旧实例留在注册表中，
再次启用时同键冲突，新实例被丢弃。若取消发生在等待旧启动任务退出时，调用方取消还可能被当成
子任务的预期退出而吞掉。自定义停止钩子主动抛出取消也会跳过清理。

单独补齐注销仍不能保证重试成功：应用层在执行前已记下整个变更快照。按
[渠道配置回滚规约](../../specs/channel_manager/S_02_channel-config-rollback.md)第 3 条，
取消不撤销已发布配置。再次提交相同配置时差异为空，中断的族和排在它后面的族都不会执行。

## 修复与边界

- 卸载开始时先取消自监听启动任务，避免创建清理任务时已排队的启动抢先运行。复用 `run_shutdown`
  顺序执行停止、按精确键和对象身份注销、实例清理，再写入 `STOPPED` 并传播取消或错误。
  保留钉钉后台等待、关机前台等待、自定义停止和 A2A 的无超时停止策略。
- 下次配置回调在等待前领取未完成的族，锁内仍读取最新配置。仅恢复原本就有的强制重启请求；
  一般中断只重新计算差异，避免重启同族未变实例。普通异常发生回滚时只归还尚未执行完的旧请求。
  已完成的族和已有不同新配置的族不重新排队。无需回写配置，也不启动额外的后台重试循环。

## 回归证据

Windows，`python -m pytest --no-cov -q -o log_cli=false`。在 `2616fd3d5` 上用 Python 3.11.18
运行新增 8 例，7 失败、1 通过（排队启动未抢跑）。候选在 Python 3.11.18、3.14.0 各 363 通过：
`tests/unit_tests/gateway/` 下的 `test_optional_channels_lifecycle`、`test_application_assembly_contract`、
`test_application_shutdown`、`test_channel_runtime`、`test_channel_catalog`、`test_channel_manager_config`、
`test_web_proxy_router_startup`、`test_channel_catalog_coverage`、`test_persistent_web_bindings`、
`test_deployment_profile`、`test_runtime_client_assembly` 和 `test_channel_dispatch_contracts`。
覆盖重复取消、启动任务退出、同键替换、多实例及未执行族重试、重试异常和并发更新。

Python 3.11.18 基线和候选各通过 `st_test/testcases_gateway/test_gateway_optional_channels_lifecycle.py`，
真实 Gateway 子进程与 StubAgentServer 的 10 个启停事件顺序不变。依赖守卫无新增反向导入。
未连接真实 IM 账号；不保证永久挂起的钩子能退出，也不提供多个实例之间的事务保证。
调整挂载、停止或配置变更检测时重跑上述场景。
