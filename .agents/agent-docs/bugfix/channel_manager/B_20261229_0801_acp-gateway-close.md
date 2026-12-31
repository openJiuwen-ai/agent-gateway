---
id: B_20261229_0801_acp-gateway-close
title: ACP 会话退出时未向 Gateway 发送 WebSocket 关闭帧
type: B
author: Beehtrix
author_email: walkin_danger@hotmail.com
modules: [channel_manager/protocol/acp]
files: [agent_gateway/channel_manager/protocol/acp/acp_connect.py, tests/unit_tests/channel/test_acp_gateway_close.py]
designs: []
design_note: 修复 ACP 渠道关闭 Gateway WebSocket 的收尾顺序，不改变消息帧、重连策略或外部接口。
---

# ACP 会话退出时未向 Gateway 发送 WebSocket 关闭帧

## 现象与影响

`AcpChannel.stop()` 调用 `_close_gateway_connection()` 后，Gateway 侧的连接仍保持打开，服务端收不到关闭帧。
websockets legacy 客户端的三项协议任务随后要等到 `close_timeout` 才结束，进程退出被拖慢；Gateway 侧看到
`no close frame received or sent`，而不是正常关闭码 1000（issue #469）。

## 根因与修复决策

`_close_gateway_connection()` 先取消并等待 reader 任务，reader 的 `finally` 在取消时把 `self._gateway_ws` 置为 `None`；
之后方法再读取 `self._gateway_ws` 时已经拿不到连接对象，`await ws.close()` 从不执行。

现在先取得连接并清空引用，再取消并等待 reader，最后对已取得的连接调用 `close()`。reader 的 `finally` 仍按身份判断，
不会清掉新连接；重连和消息处理路径不变。

## 回归证据与适用范围

- 使用 issue 的最小复现脚本，基线 `develop` 输出 `client state: 1 closed: False`、`server saw close codes: []`；
  修复后输出 `client state: 3 closed: True`、`server saw close codes: [1000]`。
- 新增 `tests/unit_tests/channel/test_acp_gateway_close.py`，reader 在取消时清空 `_gateway_ws`，断言连接被关闭且状态清空。
- `pytest tests/unit_tests/channel/test_acp_gateway_close.py tests/unit_tests/channel/test_acp_channel_unregistered_method.py` 通过；
  与 `test_acp_channel.py` 合并运行时仅 `test_main_passes_explicit_agent_server_url` 失败，该失败与本改动无关。
- 未连接真实 AgentServer；若变更 reader 收尾或关闭入口，需要重新验证关闭码与进程退出耗时。
