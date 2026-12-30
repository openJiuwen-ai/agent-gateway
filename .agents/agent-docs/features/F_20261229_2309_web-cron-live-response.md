---
id: F_20261229_2309_web-cron-live-response
title: Web Cron 通知与会话直播共用响应级订阅
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_http_routes.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: [D-20261229-2304-web-cron-live-response]
---

# Web Cron 通知与会话直播共用响应级订阅

## 决策与范围

`cron_runs_live` 继续根据任务列表访问结果和认证身份计算通知键；`session_live` 继续通过元信息
判断定时会话。两者只在成功的 Cron 分支创建 `_CronLiveResponse`。单个响应构造时订阅，
由一次性清理栈绑定原总线、键和队列。正文生成器退出和 ASGI 调用退出都关闭同一栈，后者还显式关闭
生成器。避免仅靠响应后台任务或垃圾回收；不把订阅推迟到首帧，否则发送头期间的通知会丢失。

未偏离设计。两个路径复用同一队列读取与 15 秒保活循环，保留各自的连接提示、事件 ID、回放与编码。
每个响应新增一个清理栈；每帧按流类型选择编码，不加队列、任务、锁或远程请求。
沿用总线最后退订时取消桥接的规则，不改变 `F_20261219_1709_cron-replay-expiry` 的过期策略。
非 Cron 会话和普通请求 outbound 仍走原路径，无公开接口或数据变化。

## 验证

2026-12-29，基线 `306231b8a` 与本项候选，Windows、Python 3.14.0、Starlette 1.10.0、agent-core `386ec418`。

- V1 至 V4：通过 FastAPI 路由、真实总线、替身鉴权结果和可控监听测试头部异常、取消、ASGI 2.3 断连、
  正文发送失败、同键另一观看者、发送头期间发布及正常结束。新增 10 项在基线 8 败 2 过，候选全过。
  单连接池对照见[故障记录](../bugfix/channel_manager/web/B_20261229_2309_web-cron-live-response.md)。
- `pytest --no-cov tests/unit_tests/gateway/{test_app_web_handlers,test_cron_live_bus,test_web_http*,test_outbound_lifecycle}.py tests/unit_tests/test_web_http.py`：
  基线 726 通过，候选 736 通过，两侧均跳过 `requires wave 4 gateway ops` 一项。
  包含既有直接读取及关闭、身份隔离、拒绝、回放和新帧标记用例。

未执行全仓、真实企业集群或外部 Redis 联调，未测量线上延迟。未调用 ASGI 且从未迭代的手工响应、
总线独立的在途回放查询不在保证范围内。框架断连模型或总线释放方式变化后需重验。
