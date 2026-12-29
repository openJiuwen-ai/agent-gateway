---
id: F_20261229_2131_web-proxy-pump-drain
title: Web 代理隧道统一回收双向转发任务
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_revocation_gate.py]
designs: []
design_note: 局部修复既有任务生命周期，不改变握手、协议或吊销规则。
---

# Web 代理隧道统一回收双向转发任务

2026-12-29，Refs #121。承接 [吊销接线](F_20261210_1341_agentos_auth_revocation_subscription.md)，
仅处理代理内部任务的所有权，未替代原有鉴权、投递复核和登记规则。无独立设计或契约变更。

## 决策

保留任一方向结束即停止隧道的行为。`_proxy_ws` 在等待的 `finally` 内取消未完成任务，
收集两个结果后才退出上游上下文。只等尚未结束的任务会漏掉先结束的异常；
直接把子任务异常抛给入口则会改变已成功握手后的断连语义。故仅在 DEBUG 记录异常类型，
不记录异常值；父任务取消照常向外传播。不引入共享任务池或逐帧操作，每条隧道只在退出时
检查两个结果。旧版与候选的时序见 [故障记录](../bugfix/channel_manager/B_20261229_2131_web-proxy-pump-drain.md)。

## 验证与限制

`69a7830fe` 和本次差异，Windows、Python 3.14.0、aiohttp 3.14.5、Starlette 1.10.0。
`python -m pytest --no-cov -q -o log_cli=false` 分进程执行：

- `tests/unit_tests/channel/test_web_proxy_*.py`、`test_web_revocation_gate.py` 和
  `tests/unit_tests/gateway/test_web_proxy_router_startup.py`：131 项通过，含本机 WS 回显、握手追踪和超时。
- `tests/integration/gateway/test_listener_tls.py`：11 项通过。
- 按上述顺序同进程运行，基线 138 通过、候选 141 通过，均有一项原生 Web WSS 握手测试
  在关闭扩展 CLI 服务时触发 `_stop_serving` 异常。TLS 文件单跑两侧均通过，不在本次改动中处理。

取消和发送失败使用可控端点，未接真实 AgentServer 或 IAM。修改转发协程、连接库或清理顺序后需重验。
