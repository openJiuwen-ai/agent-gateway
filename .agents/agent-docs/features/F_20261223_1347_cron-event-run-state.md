---
id: F_20261223_1347_cron-event-run-state
title: 定时任务唤醒和推送共用运行记录初始化
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/cron
files:
  - agent_gateway/cron/scheduler.py
  - tests/unit_tests/gateway/test_cron_scheduler.py
designs: []
design_note: 只复用调度器内部的运行记录查找和构造，不改事件、持久化或认领规则。
---

# 定时任务唤醒和推送共用运行记录初始化

2026-12-23，Refs #121。首次记录普通调度事件对运行记录的初始化规则。

## 决策

`_on_wake` 和 `_on_push` 都可能先遇到尚无运行记录的任务，原来各自从运行 ID 推算时间、
复制任务字段并登记状态。两处现在都在原有准入检查之后调用 `_get_or_create_event_run`。
命中时返回原对象，保留结果和占位推送进度；未命中时保留时间戳解析失败退回当前整秒、
按任务时区计算提前唤醒时间的规则。

不套用认领路径对时间戳的严格校验。手动触发有自己的会话分配，`proactive.tick` 另有执行模式和
手动触发标记，`push_update` 缺失记录时只跳过，这三条路径保持独立。

## 验证

Windows / Python 3.14，`PYTHONUTF8=1`，基线 `25f42ec81`，优先加载锁定的 agent-core 和 agent-protocol 源码。
原实现带新增断言的两种事件顺序及 Web 占位测试共 3 项通过。固定时钟核对先推送时的非法后缀回退、
先唤醒时的有效时间戳、时区、提前量、用户、同一运行对象和占位标记。

候选的调度器、认领保留、etcd 存储及消息推送单测 268 项通过，本地双节点工作区归属集成测试 1 项通过。
未跑全仓、真实集群或外部 AgentServer 联调。
