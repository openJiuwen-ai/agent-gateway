---
id: B_20261231_0704_optional-import-join
title: 可选渠道导入期间重复取消会提前放行配置清理
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files:
  - agent_gateway/application/optional_channels.py
  - tests/unit_tests/gateway/test_optional_channels_lifecycle.py
designs: []
design_note: 恢复私有导入函数等待线程结束的既有约定，不修改配置回滚或停机规约。
---

# 可选渠道导入期间重复取消会提前放行配置清理

2026-12-31，Refs #121。普通飞书、企业飞书和小艺在创建实例时通过
`_prepare_channel_module` 在线程中加载模块。这里是工厂返回前的等待，
与[挂载后启动任务的状态竞争](B_20261226_1845_channel-start-state.md)不同。

## 现象与根因

在 `8b1b408d1` 上经 `ChannelManager.set_conf` 启用飞书，在线程进入导入后阻塞它。
第一次取消保存时，`shield` 隔离了对导入任务的取消；此后直接等待 `gather`，
第二次取消会沿它取消 `to_thread` 的任务，但工作线程仍在执行。保存任务已经结束，
`_reconcile_locked` 的清理钩子和同族锁不再受实际导入进度约束。
这是本地注入重复取消复现的故障，未认定宿主正常停机一定会触发它。

## 决策和验证

由创建导入任务的函数等待同一次导入结束。单独再加一次 `shield` 仍可能让等待者提前退出；
重新发起导入也不能证明原线程已结束。具体实现与限制见[实施记录](../../features/F_20261231_0704_optional-import-join.md)。

Windows Python 3.11.18、3.14.0，运行 `pytest --no-cov -q -o log_cli=false` 选择
`tests/unit_tests/gateway/test_optional_channels_lifecycle.py -k test_optional_import_`。
干净主干用 `-c pytest.ini --import-mode=importlib` 加载候选测试，两版各 2 失败、2 通过。
导入成功和迟到的 `ImportError` 两场景均在释放线程前观察到保存已结束；
单次取消和未取消的异常传播对照通过。修复后两版混排十轮均先结束导入再执行飞书清理，
仅导入一次，保留已发布的应用配置，没有注册实例，向外传递首次取消。

补查迟到异常时，首版用 `shield` 保护导入、取消后保护 `gather`。虽然清理顺序正确，
Python 3.14.0 的 `shield` 在外层取消时给未完成的导入任务增加异常报告回调。
即使 `gather` 已收集失败，循环仍收到 `ImportError exception in shielded future`。
在上述飞书用例中转发并检查 `loop.call_exception_handler`，首版 3.14 有 1 项失败，3.11 无失败。
最终改用 `asyncio.wait` 等待任务完成，所有结果由创建者读取，两个版本各 4 项均通过。
