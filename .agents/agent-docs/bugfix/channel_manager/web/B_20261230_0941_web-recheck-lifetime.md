---
id: B_20261230_0941_web-recheck-lifetime
title: 主连接清理后仍有用户面复核继续执行并放行旧帧
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_connect.py
  - tests/unit_tests/channel/test_web_handshake_user_plane.py
designs: [D-20261230-0936-web-recheck-lifetime]
---

# 主连接清理后仍有用户面复核继续执行并放行旧帧

## 定位与修复

2026-12-30，基线 `c231e388f`，经 `_serve_channel_websocket`、`StarletteWsAdapter` 和真实
`WebChannel.handle_connection`。第一帧进入复核后让下一次接收抛 `OSError`，连接返回时还有一个复核
未结束。释放复核后，旧消息再次进入帧处理并尝试回复一次。这是服务端调用观察，不代表客户端收到响应。

消息处理任务集合不包含 `shield` 保护的共享复核；异常退出也不会等这些消息。仅取消已创建的复核
不能阻止已排队的消息随后创建新任务。按[实施记录](../../../features/F_20261230_0941_web-recheck-lifetime.md)
在连接退出时同时禁止新复核并收回原任务，不让迟到的通过结论继续派发。

## 证据与限制

- 改生产代码前加入控制接收和复核时序的用例，握手文件 20 通过、4 失败，分别为接收异常、
  连接取消、宽限期耗尽和排队帧。候选 24 项均通过。超时先局部缩短等待，最终测试将模块宽限期从 5 秒
  临时设为零。检查扩展过滤和响应调用，覆盖取消后返回允许、正常完成和同批取消单个等待者。
- 独立实验用两个适配器共用 `UserPlaneGate`、HTTPX 模拟身份中心和临时 SQLite 授权视图。
  两个握手通过后各挂起一次会话复核，取消第一条连接任务，再放行第二条。仅第一条复核收到取消；
  引擎记录两次握手查询和第二条复核查询，只有第二条触发响应，最终路由数为零。

本次处理消息循环退出时尚未通过复核的上行，不撤销已提交的业务副作用，也不提供强制终止外部 I/O 的保证。
