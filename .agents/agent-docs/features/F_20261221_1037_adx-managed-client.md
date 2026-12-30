---
id: F_20261221_1037_adx-managed-client
title: 一体机 ADX 南向客户端合并
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [extensions/adx]
files: [agent_gateway/extensions/adx/router_client.py, tests/unit_tests/extensions/test_adx_router.py, tests/unit_tests/extensions/test_adx_ssh_relay.py, tests/unit_tests/extensions/test_adx_control_files.py, tests/unit_tests/extensions/test_adx_trace_chain.py, tests/unit_tests/gateway/extensions_v2/test_resource_queries.py, tests/unit_tests/gateway/test_business_southbound_dispatch.py, tests/integration/gateway/test_link_tls_clients.py]
designs: []
design_note: 沿用 GitCode issue 452 已确认的局部重构方案，未另建仓内设计。
---

# 一体机 ADX 南向客户端合并

2026-12-21，基于 `upstream/develop` 的 `40f23a8a8` 实施 [#452](https://gitcode.com/openJiuwen/agent-gateway/issues/452)。当前约束见[一体机 ADX 托管客户端规约](../specs/southbound/S_02_adx-managed-client.md)。

## 改动前后

| 关注点 | 改动前 | 改动后 |
| --- | --- | --- |
| 谁继承公共南向入口 | 外层 `AdxRouterClient` 和内层 `_AdxManagedRouter` 分别直接、间接继承 `SouthboundAgentClient` | `ManagedRouter` 直接继承公共入口，`AdxRouterClient(AdxFileMixin, ManagedRouter)` 是实际装配的唯一客户端 |
| 普通请求 | `self._router.send_request(...)` 转发给内部对象，流式请求再包装一层迭代器 | 单次请求经 `super().send_request(...)`，流式直接继承，两者各进入一次业务分发 |
| 状态访问 | 显式转发和 `__getattr__` 并存，给外层对象写属性可能遮蔽内部状态 | 连接池、实例活动引用、通道事件和关闭状态归同一个对象管理 |
| 扩展查询 | 对外对象未通过 `ManagedRouter` 类型判断，`ops.targets()` 返回 `NOT_SUPPORTED` | 走现有只读查询逻辑，按已验证用户过滤，未改鉴权和返回字段 |

保留 ADX 健康检查和文件挂载钩子。控制面仍经 `AdxControl` 适配 ADX，传输、实例管理和业务分发沿用原实现。
对齐 `_resolve_agent` 的 `trace_id` 关键字参数，避免 SSH 在取得实例前因签名不兼容而中断。
本次保持扩展 ID、模式标识、兼容入口和类名，个人版与企业版的编排未改动。

## 回归证据

提交前已同步到 `upstream/develop` 的 `0a60b8b09`，以下为该基线上的复验结果。环境为 Windows、Python 3.11.9，依赖按 `uv sync --frozen --extra test` 安装。使用 `python -B -m pytest -q --no-cov -o log_cli=false -o addopts= --strict-markers --tb=short --asyncio-mode=auto` 加下表范围。

| 范围 | 结果与观察 |
| --- | --- |
| 新增用例先跑旧实现 | SSH 收到不支持的 `trace_id`，ADX 实例查询返回 `NOT_SUPPORTED`。两条路径在改动后均通过。 |
| 南向及 ADX 回归 | 763 项通过。覆盖 `extensions/test_adx_*`、`test_agentos_router*`、两种 SSH 中继、路由契约、网关身份、业务分发、资源目录、连接池、运行时装配、南向控制与传输，以及 `test_link_tls_clients.py::test_adx_ingress_tls_reaches_control_agent_and_web_proxy`。 |
| 应用装配与启动 | 58 项通过。覆盖 `test_application_assembly_contract.py`、`test_configured_agent_client_registration.py`、`test_gateway_main_contract.py`、`test_web_proxy_router_startup.py` 和 `test_gateway_lifecycle_trace.py`。 |

Windows 上的文件测试原先用宿主路径模拟 POSIX 路径，基线上有 6 项失败。测试改为按宿主路径取用户名，并用 PATH 中的 `sh` 在临时目录执行实际的建目录命令，本次使用 Git for Windows 提供的 `sh`。
启动测试还在基线和改动后复现了虚拟环境启动器 PID 与实际持锁进程 PID 不同的问题。使用同一 Python 3.11.9 解释器直接启动并加载工作树虚拟环境的依赖后，这组测试全部通过。未修改进程锁代码或断言。

验证覆盖本地装配、模拟 ADX 控制端和本地网络交互。未接入真实一体机，未运行全仓测试。

## 2026-12-30：Windows 非递归建目录测试的 shell 定位

Refs #121。沿用上面的 POSIX 文件系统测试，只修订 `test_adx_control_files.py` 的测试工具定位。
基线 `2616fd3d5` 在本机 Windows 的 `PATH` 只有 Git 的 `cmd`、没有 `bin` 时，Python 3.11.18 和 3.14.0
都在 `sh -c pwd` 报 `WinError 2`，尚未执行 `mkdir_container_dir`。此前[渠道绑定回归](F_20261225_1045_managed-router-channel-boundary.md)
临时补过 `PATH`，不要求开发机为单条用例修改全局配置。

Windows 优先使用 `PATH` 中的 `sh.exe`，否则从已定位的 `cmd/git.exe` 查找同一安装的 `bin/sh.exe`。
取临时目录和执行 ADX 命令复用同一可执行文件。缺少工具时明确失败，不跳过或模拟命令结果。
POSIX 仍使用 `sh`。生产实现、目录契约和依赖不变。

基线加本次测试差异，执行 `python -m pytest --no-cov -q -o log_cli=false`：

- 默认 Windows 环境，3.11 的 ADX 文件、渠道运行时绑定及同步用例 55 通过；3.14 的 ADX 文件用例 36 通过。
  真实执行缺父目录、含引号路径、重复建目录和普通文件冲突场景，检查实际文件结果。
- 3.14 将 Git 的 `bin` 加入测试进程 `PATH`，临时根目录含空格，原失败用例通过。
  3.11 独立验证两种寻址路径和空 `PATH` 的显式失败。
- 本地未验证 POSIX 或真实 ADX 集群。若 Git 安装布局或 POSIX 命令变化，重跑该文件。
