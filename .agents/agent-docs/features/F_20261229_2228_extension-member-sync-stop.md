---
id: F_20261229_2228_extension-member-sync-stop
title: 运行时停止接收成员同步并等待当前同步结束
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions_v2]
files: [agent_gateway/extensions_v2/runtime.py, agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md, tests/unit_tests/gateway/extensions_v2/test_package_events.py]
designs: [D-20261229-2223-extension-member-sync-stop]
---

# 成员同步停机顺序

2026-12-29，Refs #121。实施 `D-20261229-2223-extension-member-sync-stop`，无目标偏差。
同步 [S_01 第 3.2 节](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)，
根因及基线复现见[故障记录](../bugfix/extensions_v2/B_20261229_2228_extension-member-sync-stop.md)。

## 决策与影响

`GatewayRuntime._stop_member_sync` 在第一次等待前停止接收本实例的同步，随后取消和等待后台恢复与重试。
复用 `_package_sync_lock` 等本轮前台操作结束并清除重试状态。直接调用在等待锁前后检查停止状态；
重试安排在创建任务前复查。迟到的后台请求沿用 Task 返回值，在协程入口以取消结束，不进入同步或登记集合。

没有提前设置 `_closed`，避免改变已经受理的包切换准备时点。Web 与 CLI 仍各自拥有转发任务，
独立包回执超时不取消在途加载。每次管理同步只增加固定状态判断，不增加台账读写、普通消息或流式帧处理步骤；
仅停机等待同步临界区，未测吞吐量。未更改共享安装数据或 agent-core。

## 验证与遗留

`306231b8a` 与其上本项差异，Windows、Python 3.14.0，使用锁定 agent-core `386ec4188`。
命令入口为 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no`。

- MS-1 至 MS-3：`test_package_events.py -k 'shutdown or runtime_schedules_a_retry'`，基线用
  `-c pytest.ini --rootdir=. --import-mode=importlib` 收集候选测试并核实加载基线的 `runtime.py`，
  3 失败、1 通过；候选 4 通过。用事件控制前台返回、调用方取消、排队、后台取消清理与外层请求结束。
- MS-1、MS-2：临时目录中通过 Web `_sync_after_management`、真实装配关闭入口和临时安装记录，
  在持锁的 `containers.sync_members` 替身中控制返回及抛出 `OSError`，各 10 次通过。关停时旧装配不可见，
  处理器在放行前保留，放行后清空，外层请求仍能继续，迟到调用未进入同步，收尾后事件循环无其他任务。
- MS-4：`tests/unit_tests/gateway/extensions_v2/` 下的包事件、包管理、生命周期、管理同步、独立包启用、
  请求、应用设置、浏览器桥、包数据，另加 `tests/unit_tests/common/test_extension_cli.py`、
  `tests/integration/gateway/test_listener_tls.py` 和 `test_extension_cli_lifecycle.py`（同目录）。
  使用 `-k 'not test_data_root_and_data_assets and not test_symlinked_package_data_directory_is_refused'`
  排除两项本机缺少建链接特权的旧测试，325 通过。

未跑全仓、外部 AgentServer 或企业集群。若前台同步一直阻塞，停机会等待；不得从同步临界区重入停机。
装配顺序、成员同步锁、重试调度或管理回执路径变化时重验以上场景。
