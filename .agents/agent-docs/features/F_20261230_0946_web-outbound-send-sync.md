---
id: F_20261230_0946_web-outbound-send-sync
title: 快慢连接隔离测试按首帧写入完成同步
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files:
  - tests/unit_tests/channel/test_base_ws_channel_outbound_queue.py
designs: []
design_note: 只修正测试替身的同步点，不变更出站流控实现或对外约定。
---

# 快慢连接隔离测试按首帧写入完成同步

2026-12-30，Refs #121。补充[出站流控](F_20261217_1211_gateway_web_outbound_flow_control.md)
的验证方式。`_Peer.started` 仍表示进入发送，`first_sent` 在首帧完成解析并写入 `sent` 后才可见。
慢连接继续等开始信号；快连接等首帧后检查内容和关闭请求，另确认慢连接此时尚未写出。
不改生产调度、过载预算、超时和 1013 断言。

Windows、Python 3.14.0、agent-core `386ec418`，`e010ec5ec` 基线 105 通过、1 失败，
候选 106 项全过。`python -m pytest --no-cov -q -o log_cli=false`，范围为 `tests/unit_tests/` 下
`channel/test_{base_ws_channel_outbound_queue,web_channel_ws_sessions,web_channel_dual_protocol,web_handshake_user_plane,web_revocation_gate}.py`、
`routing/test_{ws_outbound_buffer,base_ws_channel_register,base_ws_channel_cancellation}.py`。
依赖守卫 `scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧均报既有 6 处。
重复试验和负向对照见[故障记录](../bugfix/channel_manager/web/B_20261230_0946_web-outbound-send-sync.md)。
未跑全仓、外部 AgentServer 或浏览器联调。
