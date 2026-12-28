---
id: B_20261228_2050_websocket-cancel-expiry
title: WebSocket 连续超时后旧清理任务误删下一轮取消标记
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files:
  - agent_gateway/southbound/data/websocket.py
  - tests/unit_tests/gateway/test_agent_client.py
designs: []
design_note: 恢复连接内已有的两秒迟到帧过滤，不改变请求 ID 复用策略。
---

# WebSocket 连续超时后旧清理任务误删下一轮取消标记

## 复现

对一个连接上的同一请求 ID，使用可控事件循环时钟和 `send_request`：

1. 在 0、1 秒分别超时。原实现只有一个标记，却分别排了第 2、3 秒的清理任务。
2. 第 2 秒首个标记到期。第 2.25 秒再次超时，新的过滤窗口应持续到第 4.25 秒。
3. 第 3 秒多余的清理任务按 ID 删除新标记。第 3.25 秒复用该 ID 并送入旧响应，第 4.5 秒送入新响应。
   基线调用方读到 `late`，而非 `fresh`。

另一条路径在第 1 秒第二次超时后显式断开，第 1.25 秒在新连接上建立过滤窗口，第 2.25 秒送入旧响应。
这会跨过断开前的第一个到期点，验证旧计时确实被撤销，而不只是清空了标记。

## 根因和回归

标记集合和清理任务集合各自维护，无法区分同一 ID 的不同窗口。连接现在只在建立窗口时登记一次到期动作，
断开时撤销这些动作。保持重复弃单不续期；窗口内无法区分同 ID 新旧响应，调用方仍应使用新 ID 重试。

`tests/unit_tests/gateway/test_agent_client.py::test_repeated_timeout_cannot_expire_a_later_window_for_the_same_id`
用可控套接字驱动真实接收循环。在 `f932addf4` 的南向实现上，不断开时失败、断开时通过；修复后两条路径都只收到
`fresh`。调整登记、断开或响应分发时需重验。完整范围见 [实施记录](../../features/F_20261228_2050_websocket-cancel-expiry.md)。
