---
id: B_20261231_0417_web-endpoint-hold
title: Web 端点交付前取消导致保留的实例无法空闲回收
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/managed]
files: [agent_gateway/southbound/orchestration/managed/client.py, tests/unit_tests/extensions/test_agentos_router.py]
designs: []
design_note: 落实既有 Web 活动引用交接约定，不改变平台保留策略。
---

# Web 端点交付前取消导致保留的实例无法空闲回收

2026-12-31，Refs #121。`8b1b408d1` 中，`get_agent` 已给 READY 实例增加活动计数，
`resolve_web_endpoint` 却只在部分退出分支归还。沙箱就绪检查报错后，平台状态查询由后台清理任务执行。
当请求取消时，`shield` 允许清理继续，原请求却跳过清理之后的释放。平台若保留实例，调用方既没拿到
URL 也没有释放回调。实测请求结束后计数仍为 1，模拟空闲一小时，`pop_if_idle` 仍拒绝回收。

## 回归

`tests/unit_tests/extensions/test_agentos_router.py` 中使用
`-k 'web_hold_during or web_hold_failed or web_hold_new_runtime'`。由事件控制 ADX 查询与请求取消的顺序，
等待后台查询结束，再验证保留的实例计数归零、未向平台发删除请求、达到空闲阈值后可被回收。
并发对照先持有一个成功请求的引用，确保失败调用只归还自己的份额。

| 情形 | 原实现 | 修正后 |
| --- | --- | --- |
| 清理期间取消、平台查询抛错 | 两项均残留 1 | 计数归零，原取消或错误继续传播 |
| 实例检查、HTTP 或 WS 地址构造抛错 | 三项均残留 2 | 只保留先前请求的 1，归还后为 0 |
| 首次创建后地址为空 | 返回空 URL 与回调 | 返回 `None`，计数归零 |
| 平台正常保留、不支持的协议、未申请引用 | 三项对照通过 | 仍通过 |

验证环境与适用限制见[实施记录](../../features/F_20261231_0417_web-endpoint-hold.md)。
