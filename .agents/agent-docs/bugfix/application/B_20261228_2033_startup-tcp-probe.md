---
id: B_20261228_2033_startup-tcp-probe
title: 首连探测占用事件循环使启动取消晚于握手
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/application]
files: [agent_gateway/application/connection.py, tests/unit_tests/gateway/test_gateway_connect_retry.py]
designs: []
design_note: 落实已有异步 I/O 规则，不改变首连策略。
---

# 首连探测占用事件循环使启动取消晚于握手

`_assemble_services` 同时调度首次连接和 Web 模块预加载。`_connect_with_retry` 在事件循环直接调用
`socket.create_connection`，解析地址和等待 TCP 建连期间，同一循环无法处理其他启动任务或取消。
即使只设了 0.05 秒或 0.5 秒的连接超时，也不能把它当作包含地址解析的总时限。

2026-12-28 在 Windows、Python 3.14.0 上将新增用例
`test_cancelling_during_tcp_probe_releases_socket_without_handshake` 运行于 `c7d7af183` 原实现：
替身通知探测开始，事件循环处理通知时首连任务已经结束，`not attempt.done()` 断言失败。
替身在循环线程不做阻塞等待，避免复现时死锁；在工作线程用事件控制返回。

改为让工作线程持有探测套接字的完整上下文。`f932addf4` 上的候选通过同一用例：
阻塞探测期间调用协程可被取消，随后释放工作线程，观察到上下文退出且未发起握手。
实现边界和整组回归见[实施记录](../../features/F_20261228_2033_startup-tcp-probe.md)。
现有 `.agents/rules/code-style.md` 异步安全要求已覆盖此类问题，不新增全仓规则。
