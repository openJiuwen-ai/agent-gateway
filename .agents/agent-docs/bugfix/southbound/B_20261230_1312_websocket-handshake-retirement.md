---
id: B_20261230_1312_websocket-handshake-retirement
title: 固定目标显式断开后旧握手仍能发出请求
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/websocket.py
  - tests/unit_tests/gateway/test_e2a_proxy_reconnect.py
designs: [D-20261230-1308-websocket-handshake-retirement]
---

# 固定目标显式断开后旧握手仍能发出请求

2026-12-30，本机复现。连接池关闭的是已缓存的连接对象，按需重新拨号的却是业务请求。
`WebSocketConnection` 原先直接把拨号结果赋给 `_ws`，请求在握手完成之后才取得写入代次。
显式断开即使已推进代次，也挡不住这次写入。握手失败时无条件恢复地址和鉴权头，还会重新启用重连。

## 修复依据

按方案 A 在重连锁、拨号、首帧和失败清理处核对代次，保持断开不等待网络拨号。
仅在写锁处检查无法识别迟到的握手。不能只按 URI 判定，因为断开后可能重新使用相同地址。
具体约束见[连接规约](../../specs/southbound/S_04_websocket-connection.md)。

## 复现与对照

使用 `build_static_client` 和本机 `websockets.legacy.server.serve`，服务端发出就绪首帧后以 1011 断开。
等待接收任务退出，通过 `send_request` 或 `send_request_stream` 发送新请求。
在服务端 `process_request` 用事件阻塞第二次握手，按下表放行。每种入口各三轮，
记录服务端实际收到的请求 ID、调用结果和客户端状态，结束时单独关闭残留连接。

| 第二次握手 | 基线 | 候选 |
| --- | --- | --- |
| 等显式断开返回后接受 | 六轮均收到业务帧并成功返回，连接重新就绪 | 六轮均无业务帧，`RequestNotSentError`，无连接且不可重连 |
| 等显式断开返回后拒绝，HTTP 503 | 六轮均无业务帧，均恢复了重连资格 | 保留握手错误，六轮均无业务帧且不可重连 |
| 不断开，正常接受 | 六轮各收到一次请求 | 相同，单次响应和流式首片均成功 |

在旧实现上，新增的四个负向用例分别复现迟到拨号成功、拒绝后恢复配置、迟到首帧和等待者跨代、
取消清理覆盖显式断开。正向用例另验同代等待者仍能在前一请求取消后携原鉴权头重连。
版本、范围和限制见[实施记录](../../features/F_20261230_1312_websocket-handshake-retirement.md)。
