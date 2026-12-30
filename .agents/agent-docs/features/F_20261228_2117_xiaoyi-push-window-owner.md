---
id: F_20261228_2117_xiaoyi-push-window-owner
title: 由小艺用户推送任务连续处理待发批次
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/im_platforms/xiaoyi
files:
  - agent_gateway/channel_manager/im_platforms/xiaoyi/xiaoyi_connect.py
  - tests/unit_tests/gateway/test_xiaoyi_team_delivery.py
designs: []
design_note: 小艺通道内部修复离线发送任务的生命周期，不改变寻址、协议和失败策略。
---

# 由小艺用户推送任务连续处理待发批次

2026-12-28，Refs #121。`dispatch_to_session` 经 `XiaoyiChannel.send` 将非活跃用户的团队消息
交给推送合并窗口。此前一次发送结束即撤销任务，未检查其间到达的下一批消息。
见[故障与复现](../bugfix/channel_manager/B_20261228_2117_xiaoyi-push-window-owner.md)。

## 决策

- 每个 `agent_id` 的发送任务按批次循环，取走当前缓冲后再等待 webhook。
  新消息进入独立缓冲。用首条消息的单调时钟时间计算剩余等待，前一批结束时若已到期就不再等完整窗口。
  同一用户在慢请求期间收到的待发消息合并处理；不同用户各自调度。
- `_send_push_batch` 只负责一批的摘要、正文、最近非空 `push_id` 和发送异常。
  去掉未使用的逐条摘要切片，不为每条消息另起发送任务，避免同一用户请求并发和乱序。
  停止仍取消任务并清空缓冲，旧任务只清理自己的登记。未修改在线 WebSocket 或非团队投递。

## 验证

Windows、Python 3.14，基于 `df081d333` 验证并在变基至 `b6b9525c7` 后复跑。`python -m pytest --no-cov` 运行
`tests/unit_tests/` 下六个 `test_xiaoyi*.py`、`gateway/` 的 `test_channel_dispatch_contracts.py`、
`test_channel_manager_app_routing.py`、`test_channel_manager_file_fanout.py`、`test_fanout_origin_fallback.py`、
`test_session_live_dispatch.py`、两份通道目录测试、`test_optional_channels_lifecycle.py` 和
`routing/test_session_subscription_cleanup.py`，两次均为 241 项通过。反向依赖守卫含测试无新增命中。
可控时钟下默认 15 秒窗口已过去 6 秒、20 秒时，下一批传给 `sleep` 的等待分别为 9 秒、0 秒。
未验证真实手机、外部平台或高负载。合并窗口、通道复用或 webhook 时序变化时需重验。
