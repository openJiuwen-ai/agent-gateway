---
id: B_20261220_1321_session-delete-completion
title: 会话删除失败时保留上下文，完成快照先到时仍能释放
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/lifecycle_handlers.py
  - tests/unit_tests/gateway/test_lifecycle_pending_delete.py
designs: []
design_note: 修正既有会话删除结果的判断和轮询时序，不改变 RPC 或事件格式。
---

# 会话删除结果与上下文释放

## 现象与根因

!1052 检视，Refs #121、#240。`9395a85c7` 以 `completed` 判断操作结束，
未区分删除成败。模拟 `ok=false` 或 `deleted=false` 的完成快照时，仍会触发
删除回调。若快照早于受理响应到达，下一轮又会因版本号相同跳过它，直到
300 秒超时才释放。两种情况都在 `session.delete` 注册入口复现。

## 修复决策

- 对已结束的会话删除，直接响应和轮询均检查 `ok` 和 `deleted`。明确失败的
  完成快照结束本次等待，保留上下文和忙碌状态，不合成 `session.deleted`。
  不能只跳过回调而保留等待记录，否则超时仍会释放。超时兜底沿用原策略。
- 不要求 `deleted=true`。对照本地 jiuwenswarm `ae33ea345` 的
  `session_archive.py::_complete_session_delete`，成功结果含 `ok=true`，
  `deleted` 在生命周期状态中，不一定出现在 `result` 中。
- `project.lifecycle` 返回全量快照。每轮仅处理发起轮询时已经登记且未被
  替换的删除记录，避免上一轮结果取消新受理的重试。相同版本可处理晚登记的
  记录，客户端通知仍按原规则去重。批量结果先完成登记，再等待各项回调。

## 验证

Windows、Python 3.14，基于 `9395a85c7` 的工作区。修复前两条失败快照用例
均误触发回调，快照先到用例超时。另用批量结果和可控的 RPC 返回顺序复现
未删除项被清除忙碌状态、旧轮询取消重试的问题。修复后运行 `python -m pytest
--no-cov`，选择 `test_lifecycle_pending_delete.py`、`test_lifecycle_handlers.py`、
`test_session_context_release.py`、`test_tui_lifecycle_routing.py`、
`test_web_channel_organization_processing.py`、`test_gateway_audit_events.py`，
共 192 项通过。使用模拟 RPC，未连接真实 AgentServer；若轮询改为增量事件流，
需重新验证快照先于受理响应的场景。
