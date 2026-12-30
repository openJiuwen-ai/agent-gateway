---
id: B_20261229_2309_web-cron-live-response
title: Web Cron 直播发送中断后残留订阅和 Redis 桥接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_http_routes.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: [D-20261229-2304-web-cron-live-response]
---

# Web Cron 直播发送中断后残留订阅和 Redis 桥接

## 现象与根因

`GET /api/v1/cron/runs/live` 和 `GET /api/v1/sessions/{session_id}/live` 的定时任务分支中，
订阅早于响应头发送，而退订在正文生成器的 `finally`。头部发送失败时，未启动的生成器不会执行清理；
发送正文失败时，生成器也可能仍停在 `yield`。总线仍把队列当作活跃观看者，最后一条连接离开后
仍可持有 Redis 监听。仅关闭未启动的生成器不能修复首部失败。

由持有订阅的流式响应在 ASGI 退出时同步退订本队列，保留直接迭代的清理入口。
不在 Web 层直接取消共享桥接：同键观看者可能仍在线。实现与回归见
[实施记录](../../../features/F_20261229_2309_web-cron-live-response.md)。

## 连接池对照

2026-12-29，在 Windows / Python 3.14.0 对照 `306231b8a` 和本项候选。仓外实验用真实 FastAPI
注册、`CronLiveBus`、内置 `RedisClient` 和 redis-py 8.0.0 `ConnectionPool(max_connections=1)`。
替换路由查询结果和网络读写，令回放返回空列表，等订阅进入监听，再取消 ASGI 请求任务或令响应头发送报错。
检查异常类型，退订后等待原桥接任务退出，再向同一池借连接；每次实验收尾清理残留。

两条路径、两种中断各重复 10 次。基线 40 次均残留队列及活跃桥接，借连接均触发 `MaxConnectionsError`；
候选 40 次均移除订阅、桥接取消结束、连接可再借。只证明已进入监听的场景，不代表连接建立中断、
真实网络或外部服务已验证。响应退出只负责发起最后一位观看者对应的取消，不等待网络关闭。
