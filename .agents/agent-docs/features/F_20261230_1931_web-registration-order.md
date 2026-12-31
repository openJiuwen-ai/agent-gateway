---
id: F_20261230_1931_web-registration-order
title: Web 重连按物理连接首次注册顺序认领在途回复
type: F
author: mingo007
modules: [channel_manager/web]
files: [agent_gateway/channel_manager/web/web_connect.py, tests/unit_tests/gateway/test_web_channel_orphan_routing.py]
designs: []
design_note: 仅修正 Web 通道内部的连接先后判定，沿用既有续投契约。
author_email: maoqiming1@huawei.com
---

# Web 重连按物理连接首次注册顺序认领在途回复

2026-12-30，基于 `2616fd3d5`，Refs #121。

## 实施与取舍

`WebChannel.register_ws` 在首次注册物理连接时、首次等待前分配通道内递增序号。
握手可以暂时没有会话；同一连接后续绑定会话或逐请求重注册都不刷新序号。
断连记录保存原连接序号。新连接先注册或旧连接先注销，两条认领路径都要求后继序号严格更大。
单调时钟仍负责认领宽限期；不把时间精度当成注册顺序，也不为每次消息发送增加计数或等待。

这项修复只决定谁更晚注册，不替代[请求断连续投策略](F_20261224_1213_web-orphan-delivery-policy.md)。
同主体、同会话、唯一匹配和已认领后的投递规则不变。复现及未放宽比较的理由见
[故障记录](../bugfix/channel_manager/web/B_20261230_1931_web-registration-order.md)。

## 验证

Windows，`python -m pytest --no-cov -q -o log_cli=false`：

- Python 3.11.18：`tests/unit_tests` 下 `test_web_*`、`test_outbound_*`、`test_base_ws*`
  共 1,015 项通过，2 项因依赖 wave 4 gateway ops 跳过，含原先失败的三项重连生命周期测试。
- Python 3.14.0：出站生命周期、断连续投、请求回退 78 项及本地 `test_gateway_message_trace.py`
  集成 72 项通过。新增用例在广播入口核对收件人，集成测试覆盖实际 WebSocket 写出，未模拟生产网络断线。
- `scripts/check_no_jiuwenswarm_import.py --include-tests` 对照基线新增 0 处。未运行全仓或外部 AgentServer 联调。
