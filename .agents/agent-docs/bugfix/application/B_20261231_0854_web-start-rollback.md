---
id: B_20261231_0854_web-start-rollback
title: Web 启动回滚中断后残留注册或丢失启动错误
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application]
files:
  - agent_gateway/application/connection.py
  - agent_gateway/application/optional_channels.py
  - agent_gateway/application/single.py
  - tests/unit_tests/gateway/test_application_assembly_contract.py
  - tests/unit_tests/gateway/test_application_shutdown.py
designs: [D-20261229-1014-application-shutdown]
---

# Web 启动回滚中断后残留注册或丢失启动错误

2026-12-31，Refs #121。落实[单进程停机设计](../../designs/active/D-20261229-1014-application-shutdown/design.md)
的部分启动和原错优先规则，见[停机规约](../../specs/application/S_01_application-shutdown.md)。

## 现象与根因

`ChannelMountPlan.mount_web_core` 在启动成功后才接管 Web 键，但注册与运行记录在监听之前已经写入。
等待就绪或启动更新器时取消，`on_start` 的普通异常分支不会执行。即使宿主再调用 `stop_web()`，
旧实例仍可能留在管理器中。若同键已被另一实例接管，原运行记录也未移除。

另有两个等待点会改写失败结果：监听失败后收回就绪任务时再次取消，或回滚 Web 时停止报错或被取消。
例如更新器启动先抛 `OSError`，随后停止被打断，`run_single` 只收到取消，按正常退出返回。

## 修复取舍

每个创建者等待自己负责的任务，显式传入正在传播的异常，收尾后在原处重抛。
就绪检查只取消等待任务；Web 启动函数仍先调用 `stop()`，再收回服务任务。取消和普通启动失败共用
挂载回滚，按键和对象身份撤销本实例登记。不提前把键交给挂载计划，否则两个所有者都可能停止同一监听；
只 `shield` 一次也可能让调用者在清理结束前离开。

## 回归

Windows，Python 3.11.18 和 3.14.0，`python -m pytest --no-cov -q -o log_cli=false`。
在 `8b1b408d1` 上仅换入两份测试，按 `-k "web_start_error or web_mount_cancellation or web_start_failure_stops"`
筛选，两个版本均为 6 失败、1 对照通过。事件控制取消时点，核对异常身份、同键替换、停止次数和宿主退出结果。

两个版本的主干对照各 338 通过，修复后各 344 通过（装配、停机、可选渠道、运行记录、管理器配置、
目录和 Runtime、登录、AG-UI 回归）。另跑 `test_gateway_listener_lifecycle`、`test_web_channel_dual_protocol`
与 `test_gateway_shutdown_contract` 各 36 通过，和前组去重后每版 376 项。生命周期追踪集成各 3 通过。
真实网关子进程接 StubAgentServer，启停顺序、同工作区重启、重复进程拒绝各 3 通过；
Unix SIGTERM 监听停机在 Windows 跳过。未接真实 AgentServer。

仓外用真实 `WebChannel` 绑定回环随机端口，在更新器启动处注入取消或错误，
暂停 `stop()` 并连续两次取消挂载方后放行。两版各 2 项通过：保留首次取消或错误、连接以 1001 关闭、
无残留注册或监听任务，原端口可立即重新绑定。此验证不覆盖进程信号。

变更就绪等待、交接时点或执行器时应重跑以上场景。不保证阻塞不返回或内部抛错的组件已释放全部资源。
