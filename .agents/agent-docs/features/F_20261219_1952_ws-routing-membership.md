---
id: F_20261219_1952_ws-routing-membership
title: 按 WebSocket 连接索引逻辑路由
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/routing
files:
  - agent_gateway/routing/base_ws_channel.py
  - tests/unit_tests/routing/test_base_ws_channel_register.py
designs: []
design_note: 只调整共享通道的逻辑路由索引，不改物理寻址、出站队列或协议。
---

# 按 WebSocket 连接索引逻辑路由

2026-12-19，Refs #121。首次记录 `BaseWsChannel` 的反向路由索引。

## 决策

Web 断连先获取该连接的路由快照，再移除连接。原先两步都遍历所有路由桶，
显式切换窗口与异步查询也要扫描其他连接。现在在同一索引内维护路由到连接列表、
连接对象标识到路由集合的映射，沿用注册锁。Web 和 TUI 停止时原有的 `clear()` 同步清理两侧。

每个非空桶记录创建次序，快照只排序当前连接的路由。直接按加入顺序返回会改变晚加入共享桶的结果。
移除按物理对象身份匹配，保留同桶其他连接及其顺序。每条成员关系和每个活跃桶增加常量空间；
单个大共享桶内删除仍需遍历该桶。注册、删除和清空必须通过索引完成，消费者只读连接列表。

## 验证

Windows / Python 3.14，基线 `2b2c7483c`。预置 2,000 个共享端的路由桶，目标连接逆序加入最后和第一个桶。
记录共享端 `__eq__` 调用，取快照和断连分别由 2,000 次降为 0 次；快照仍按桶创建顺序，断连后保留全部对端路由。
固定随机种子 121，对 32 个连接、60 条路由执行 4,000 次注册、切换与断连，逐步对照普通字典和列表模型，
查询结果一致，最终两侧索引、桶次序与写任务均清空。

在测试进程优先加载仓库指定的 `agent-core` 源码 `c08d6f8a5`，运行 `pytest --no-cov -q`：
`tests/unit_tests/routing`，`channel` 下的 `test_base_ws_channel_outbound_queue.py`、`test_web_channel_ws_sessions.py`、
`test_web_a4p_identity.py`，以及 `gateway` 下的 `test_web_channel_orphan_routing.py`、`test_web_connect_interrupt_synth.py`、
`test_tui_lifecycle_routing.py`、`test_tui_request_correlation.py`、`test_gateway_listener_lifecycle.py`、`test_app_web_handlers.py`。
基线 710 通过，本分支 714 通过，两者均 4 跳过、2 失败：慢连接测试在发送开始后立即检查 `chat.final`，
Web 监听器停止测试报 `_stop_serving` 属性错误。后者与路由目录单独复跑通过。未跑全仓测试。
