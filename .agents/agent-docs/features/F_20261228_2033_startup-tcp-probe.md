---
id: F_20261228_2033_startup-tcp-probe
title: 将启动时的同步 TCP 探测移出事件循环
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files: [agent_gateway/application/connection.py, tests/unit_tests/gateway/test_gateway_connect_retry.py]
designs: []
design_note: 仅调整 application 内部探测的执行位置，保留首连契约。
---

# 将启动时的同步 TCP 探测移出事件循环

2026-12-28，Refs #121。独立的启动执行边界调整，沿用 [S_03_static-client](../specs/southbound/S_03_static-client.md)
的首连策略。触发路径和失败对照见[故障记录](../bugfix/application/B_20261228_2033_startup-tcp-probe.md)。

## 决策与边界

`start_client` 需要首连时使用注入的 `_connect_with_retry`。每次尝试通过 `asyncio.to_thread`
调用整个 `_tcp_ready`，只将布尔结果交回事件循环。若仅在线程中打开套接字，等待者被取消时可能拿不到它来关闭。
重试上限、退避、目标、超时、异常映射与 WebSocket 握手仍由原逻辑决定。
每次尝试多一次线程池调度，不涉及逐请求或逐帧路径。取消不会中断已经运行的系统调用，
工作线程返回后自行关闭套接字，不再触发握手。没有改动客户端的断线恢复策略。

## 验证与限制

Windows / Python 3.14.0，仓库虚拟环境。`c7d7af183` 上默认 GBK 环境的两个非企业装配子进程测试解码失败，
干净基线同样复现，`PYTHONUTF8=1` 后两项均通过。变基至 `f932addf4` 后用 UTF-8 执行
`python -m pytest --no-cov -q -o log_cli=false`，在 `tests/unit_tests/gateway/` 下选取
`test_gateway_connect_retry.py`、`test_application_assembly_contract.py`、`test_gateway_listener_lifecycle.py`、
`test_runtime_client_assembly.py`、`test_deployment_profile.py`，130 项通过。
本机重试用例将间隔设为 0，仍执行并核对 240 次探测。依赖守卫含测试相对 `c7d7af183` 新增 0 处。

另以 `asyncio.start_server` 监听本机随机端口，真实 TCP 探测对端观察到 EOF，模拟 `connect` 只收到一次原 URI。
未连接真实远端 AgentServer，未测启动延迟。首连装配、线程池或重试策略变化时需重验。
