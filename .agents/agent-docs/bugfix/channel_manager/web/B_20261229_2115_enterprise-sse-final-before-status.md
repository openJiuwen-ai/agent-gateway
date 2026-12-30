---
id: B_20261229_2115_enterprise-sse-final-before-status
title: 企业版聊天 SSE 在停止状态早到时丢失 chat.final
type: B
author: hanjiahui
author_email: hanjiahui5@huawei.com
modules:
  - agent_gateway/channel_manager/web
  - agent_gateway/message_handler
files:
  - agent_gateway/channel_manager/web/outbound.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/message_handler/message_handler.py
  - tests/unit_tests/test_web_http.py
  - tests/unit_tests/gateway/test_enterprise_http_sse_stream_ended.py
designs: []
design_note: 按问题日志中已确认的 9263 修改方案修复企业版 HTTP SSE 收束顺序，不新增独立设计编号。
---

# 企业版聊天 SSE 停止状态早到导致丢失 chat.final

GitCode #9263 中，企业版单 Agent 问候在并发压测下偶发已经收到 `chat.delta`，随后 HTTP SSE 以 `chat.processing_status(false)` 结束，客户端没有 `chat.final`。AgentServer 侧业务成功。

## 现象与影响

企业版 `HttpSseOutbound` 把本请求非 idle 的 `processing_status(false)` 当成 SSE 结束帧。提交态停止状态可以先于 `chat.final` 写入同一条聊天 SSE。迭代器返回后 request outbound 被注销，晚到的 `chat.final` 记为 `request-target-gone`。

正常成功轮仍是先 `chat.final` 再停止状态。本次修复只处理倒序和请求流结束时的放行，不改变个人版、团队 `idle=true`、`session.live`、无正文收尾和 `awaiting_user_input` 的现有结束条件。

## 关联设计与当前契约

无独立 D。依据问题目录中的 `9263-修改方案.md`：早到的本请求最终停止状态先扣住，`chat.final` 入队后再补发；请求流结束标记按 `robot_messages` 顺序放行仍被扣住的状态。停止状态一旦真正发给客户端，仍结束该次聊天 SSE。

## 根因与修复决策

根因是企业版把可能早到的业务状态帧同时当成了传输结束信号，并且关流后不再补发已在路上的内容终态。

修复选择 Gateway 出站扣帧，而不是只改 AgentServer 发送顺序。同流只能保证读取顺序，不能单独消除跨路径倒序。请求流结束标记放在 `robot_messages` 末尾，避免在 `chat.final` 尚未投递到 outbound 时提前放出停止状态。

未采用“等请求流结束再发 status”作为成功轮的默认时机，以免正文已经出现后界面继续转圈。

## 回归证据与适用范围

本地企业版环境下：

- `tests/unit_tests/test_web_http.py` 中新增/更新的 outbound 用例通过，覆盖倒序、正常顺序、无正文收尾、idle、session.live、awaiting_user_input、流结束放行。
- `tests/unit_tests/gateway/test_enterprise_http_sse_stream_ended.py` 覆盖请求流结束后发布内部标记、`chat.final` 之后才发标记、WebChannel 拦截标记且不转发给客户端，以及暂停路径由标记放行仍被扣住的停止状态。
- 个人版下去掉 `JIUWENSWARM_EDITION` 后，`chat.final` 仍结束 SSE。
- 回放脚本 `_replay_outbound_current.py`：倒序输入现在送出 `chat.final` 然后 `chat.processing_status`，队列剩余 0。

未在本机复跑 100～400 并发问候压测。`test_issue_5448_*` 的 HTTP 用例因当前借用的 jiuwenswarm venv 缺少 `openjiuwen.core.extension.conflicts` 未能执行，不记为通过。

## 防错模式与资料同步

企业版聊天 SSE 不得在本轮已输出正文、但 `chat.final` 尚未入队时，把最终 `processing_status(false)` 发给客户端并结束流。问题目录已有根因分析和修改方案。本记录归档 Gateway 侧实际修复。

## 遗留与后续

- AgentServer 成功轮仍建议保持先 `chat.final` 后最终 status，作为加固，不是本次主修复。
- 需要在完整 agent-gateway 测试环境和 9263 同款并发问候中再验一次。
- 前端停读条件本次未改。
