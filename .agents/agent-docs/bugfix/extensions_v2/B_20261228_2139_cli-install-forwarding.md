---
id: B_20261228_2139_cli-install-forwarding
title: 本机 CLI 安装处理器取消后转发任务仍在运行
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/management/local_cli.py
  - tests/unit_tests/gateway/extensions_v2/test_management_sync.py
designs: []
design_note: 落实 S_01 已有的组合包转发任务清理规则，不改安装协议。
---

# 本机 CLI 安装处理器取消后转发任务仍在运行

`LocalControl` 只登记连接处理器。安装处理器另建任务请求 AgentServer，轮询期间等待的是
`asyncio.wait` 或 `sync_container_members()`，取消不会自动传给转发任务。
因此不能靠外层等完处理器来证明转发已经停止，也不能靠一次 `cancel()` 确认清理结束。

在 `974299ddd` 上通过 `start_local_cli` 注册的处理器触发安装。等待转发、执行成员同步时分别取消，
两例都观察到处理器在子任务清理放行前已结束；同步失败后保留正常回执的对照通过。
修复后 `test_management_sync.py` 中的 `test_cli_install_cancellation_drains_forwarding`
还验证再次取消不会中断子任务清理，清理异常记入日志，调用方收到首次取消。
本地任务终止不保证远端变更回滚；验证范围见[转发收尾记录](../../features/F_20261225_1812_extension-forward-drain-ownership.md)。
