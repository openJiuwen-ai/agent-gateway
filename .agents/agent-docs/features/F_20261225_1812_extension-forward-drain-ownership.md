---
id: F_20261225_1812_extension-forward-drain-ownership
title: 扩展管理转发任务取消收尾
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web, extensions_v2]
files: [agent_gateway/channel_manager/web/extension_package_handlers.py, agent_gateway/extensions_v2/management/local_cli.py, tests/unit_tests/gateway/extensions_v2/test_management_sync.py]
designs: []
design_note: 单一 helper 的任务所有权修复，不改变管理接口、响应格式或 AgentServer 契约，因此无需独立设计。
---

# 扩展管理转发任务取消收尾

## 关联依据

- 规约：[Gateway 扩展运行时规约](../../../agent_gateway/extensions_v2/docs/specs/S_01_gateway-extension-runtime.md)第 3 节。
- 日期：2026-12-25。
- 实际实施范围：`_forward_with_member_sync()` 在调用方取消时取消并等待其创建的 proxy task 结束后，再传播取消。

## 背景与决策

组合包管理请求需要一边等待 AgentServer 转发，一边轮询本域成员同步。`_forward_with_member_sync()` 因此创建 proxy task，并在轮询循环结束后等待它。

原实现的 `finally` 在任务未完成时只调用 `cancel()` 就返回。调用方收到 `CancelledError` 时，内部转发任务可能仍在执行取消清理，helper 已经不再拥有其最终收尾。现在 `finally` 在必要时取消任务，并用 `asyncio.shield` 循环等待任务真正结束；等待期间再次到来的取消不会打断 drain，原调用方的取消仍继续向外传播。未沿正常 `await task` 路径传播的任务异常会在 drain 完成后记录告警，已经向调用方传播的同一异常不会重复记录。

没有把任务交给调用方管理：proxy task 只由 helper 创建，调用方既拿不到也无法安全收尾。没有引入超时：这里需要等待取消清理完成，超时会重新留下仍在运行的任务。没有改变独立 Gateway 包启用回执路径：该路径直接等待转发结果，不创建额外任务。

## 实际执行与证据

| 执行日期 / 验证范围 | 实现版本与环境 | 命令 / 复现步骤 | 实际结果 | 未覆盖项 / 失败原因 |
| --- | --- | --- | --- | --- |
| 2026-12-25 / 取消收尾前置 | 基线 `b00abf292ebd7e2fa5365f38e33ecbffd58d5dbf`，Windows，Python 3.14.0 | `test_management_sync.py -k drains_proxy_task_when_caller_is_cancelled` | 失败：调用方收到取消时 `drained` 仍为 false | 本地 `.venv` 缺少上游扩展模块；使用 uv 缓存中的 `openjiuwen 0.1.22` 临时置于 `PYTHONPATH` 首位 |
| 2026-12-25 / 管理同步回归 | 候选工作区，Windows，Python 3.14.0 | `test_management_sync.py --no-cov -q` | 通过 49 项 | 同上，未使用 CI 钉住的完整依赖环境 |
| 2026-12-25 / 检视意见回归 | 同一候选 | `test_management_sync.py -q` | 通过 51 项，覆盖重复取消与取消期间任务异常告警 | 同上，未使用 CI 钉住的完整依赖环境 |
| 2026-12-25 / 扩展管理相邻回归 | 同一候选 | `test_gateway_package_management.py --no-cov -q` | 通过 90 项 | 未连接真实 AgentServer 或执行真实容器安装 |
| 2026-12-25 / 差异检查 | 同一候选 | `git diff --check` | 通过 | 无 |

## 验证结论与遗留

- 已证明范围：helper 被取消时会取消并等待内部 proxy task 完成清理，重复取消不会打断 drain；未正常传播的任务异常会留下告警，普通组合包管理和相邻扩展管理路径保持通过。
- 未覆盖范围：本地回归使用缓存的 `openjiuwen 0.1.22` 代替仓库钉住版本，完整依赖矩阵由 CI 验证；未进行真实容器安装联调。
- 已知遗留：无。

## 2026-12-28：本机 CLI 安装入口

上述 Web 入口的决策继续有效。CLI 通过 `fetch_agent_unary` 取得结果而非写回 Web 响应，因此在
`local_cli.py` 内沿用相同的任务归属规则，不依赖 Web 私有 helper。见[中断证据](../bugfix/extensions_v2/B_20261228_2139_cli-install-forwarding.md)。
轮询和成员同步期间接到取消时，处理器只发出一次转发取消请求，再使用不会向子任务传播取消的
`asyncio.wait` 等待其结束，记录未被消费的异常后重新抛出首次取消。正常安装保留 0.5 秒轮询和成功后的同步，
其他操作不经过轮询。没有为每次轮询新增任务，也没有把转发交给后台恢复任务。

在 `974299ddd` 加本次修改的 Windows / Python 3.14 环境中，`python -m pytest --no-cov` 选择
`test_management_sync.py`、`test_gateway_review_hardening.py`、`test_gateway_package_management.py`
及 `test_e2a_proxy{,_trace,_reconnect}.py`，203 通过，1 项因不能创建符号链接跳过。
本机回环通过 `LocalControl` 和真实 E2A 代理、使用模拟 AgentServer 客户端验证安装、重载回执及处理器取消后的清理，
活动处理器归零。未安装真实组合包；转发、轮询或关闭流程变化后需重验。
