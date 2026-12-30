---
id: B_20261230_1329_websocket-failure-owner
title: WebSocket 旧连接迟到的收发错误中断新请求
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files: [agent_gateway/southbound/data/websocket.py, tests/unit_tests/gateway/test_e2a_proxy_reconnect.py]
designs: [D-20261230-1323-websocket-failure-owner]
---

# WebSocket 旧连接迟到的收发错误中断新请求

2026-12-30，Windows，Python 3.14.0，基线 `77a34a4bd`。

## 原因与决策

旧套接字的一侧先报告关闭，另一侧仍在等待 I/O。旧实现既在接收循环内反复领取当前代次，
又在收发异常后无条件重置当前连接、向所有队列报告失败并派发通知。即使新连接已经收到首帧，
旧写入错误也能清掉它。反过来，旧接收错误还能让新请求在服务端已收到请求时失败。

按 `D-20261230-1323-websocket-failure-owner` 将任务和故障绑定原代次。
不能只在托管池去重，固定目标复用同一连接对象，队列更早就已被污染。也不在连接层重放业务请求。
见[连接规约](../../specs/southbound/S_04_websocket-connection.md)。

## 复现和验证

`test_e2a_proxy_reconnect.py` 的 `test_late_send_failure_does_not_reset_replacement` 两种参数
在基线均检出新套接字被清空；`test_late_receive_failure_does_not_fail_reconnected_request` 检出新代理请求失败。

本机 WebSocket 服务经 `build_static_client` 接入，单次和流式各做三轮。仅用事件控制首条真实套接字
的 `send` 调用或 `recv` 异常返回时机，服务端记录握手与请求 ID，连接回调记录通知次数。

| 场景 | 基线 | 候选 |
| --- | --- | --- |
| V1 暂停旧写入，对端以 1011 关闭，等新请求重连就绪再放行旧写入 | 6 轮新请求均未写出，通知各两次 | 6 轮成功，通知各一次 |
| V2 暂留旧接收的关闭异常，旧写入先失败，新请求已到服务端时放行旧异常，再发新响应 | 6 轮新请求均报错，通知各两次 | 6 轮成功，通知各一次 |
| V3 暂停旧写入，显式断开并重新建连后放行 | 6 轮均多一次通知和一次握手 | 6 轮均无通知，只有两次握手 |

候选 18 轮服务端都只收到一次新请求，旧请求仍报 `RuntimeError`。这验证受控交错，不代表生产出现频率。
没有使用真实 AgentServer。修改重连、写锁、接收任务或故障通知时应重新验证。
