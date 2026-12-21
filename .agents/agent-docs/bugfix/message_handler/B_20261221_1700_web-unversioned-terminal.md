---
id: B_20261221_1700_web-unversioned-terminal
title: Web 轮次通知抢先到达导致会话结束状态被丢弃
type: B
author: zhongxiaotian
author_email: zhongxiaotian@huawei.com
modules: [message_handler, channel_manager]
files:
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/channel_manager/im_platforms/message_dedup.py
  - tests/unit_tests/channel/test_im_message_deduplicator.py
  - tests/unit_tests/gateway/test_message_handler_processing_status.py
  - tests/unit_tests/gateway/test_stream_round_terminal.py
designs: [D-20261217-0115-processing-status-dedup]
design_note: null
---

# Web 轮次通知抢先到达导致会话结束状态被丢弃

## 现象与原因

集群模式发送 `/evolve_simplify pptx` 后，回复已显示，任务仍在转圈。Gateway 先收到无版本的轮次结束通知，将该请求记为已结束。随后 AgentServer 发来同一请求的会话空闲状态（revision 4），Gateway 按请求去重时将其丢弃。Web 已收到版本 3 的忙态，无法用无版本通知结束计时。

!1087 在下一轮开始时清除上一轮记录。这里两帧属于同一轮，中间没有新的忙态。

## 修复

Web 的 `chat.processing_status` 同时满足 `is_processing=false`、`is_complete=true` 且缺少有效版本时，临时登记该请求。允许后续通过版本检查的权威终态确认一次。若权威终态先到，仍拦截迟到的通知。两类记录共用原有容量、淘汰顺序和重置条件。飞书等渠道保持每轮一次。

## 回归

- 在 `198354fc0` 复现 4 个 Web 用例失败，2 个飞书对照用例通过。修复后 18 个相关测试文件共 431 项通过，覆盖两种顺序、重复帧、版本来源、流式与推送、常驻多轮及飞书去重。
- 使用 JiuwenSwarm `releases/0.2.11` 的 `c9c4335ee`，仅替换 Gateway。浏览器中依次发送斜杠命令、两轮普通问答和缺参命令，分别收到版本 4、8、14、18 的空闲状态。每轮发送按钮恢复，刷新后保持空闲。
- WebSocket 并发验证中，斜杠命令先返回时版本 7 仍为忙，普通问答结束后版本 8 转为空闲。未连接真实飞书客户端。

见 [出站状态帧去重规约](../../specs/message_handler/S_01_processing-status-dedup.md)。
