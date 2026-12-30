---
id: B_20261231_0452_web-proxy-stop-drain
title: Web 代理停机取消后残留会话或提前返回占用中的端口
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files: [agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, tests/unit_tests/channel/test_web_proxy_stop.py]
designs: [D-20261231-0442-web-proxy-stop-drain]
---

# Web 代理停机取消后残留会话或提前返回占用中的端口

2026-12-31，`8b1b408d1`。启动两个回环监听并分别取得 WebSocket 与 HTTP 客户端会话。
等两个监听都收到停止请求后，取消 `close_all` 一次，端口可复用，但两个会话仍打开。
分两个事件循环调度轮次连续取消，`close_all` 或注册表撤销返回时两个端口都不能立即重绑。
这证明返回时仍被占用，不表示永久泄漏。该问题来自本地复现，不是既有远端 UT 失败。

## 原因与修复

移出绑定表后，单次 `shield` 只能防住第一次取消，第二次直接传入关闭任务。
第一次取消也会在关闭会话前重新抛出。等待重试任务时使用的宽泛取消捕获还可能吞掉调用方取消。
默认 `gather` 遇到第一个异常就返回，其余停止工作可能仍在运行。

由管理器等待被摘除的整批资源，区分主动取消重试任务和外部取消，等到最后才报告结果。
不重启已提交的关闭操作，不以加长监听超时替代收尾。故障注入和真实监听的覆盖及限制见
[实施记录](../../features/F_20261231_0452_web-proxy-stop-drain.md)，
当前释放边界见[监听规约](../../specs/agentos/S_03_web_tls_listeners.md)。
