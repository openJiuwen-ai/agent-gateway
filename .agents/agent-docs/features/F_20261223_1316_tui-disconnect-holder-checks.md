---
id: F_20261223_1316_tui-disconnect-holder-checks
title: TUI 断连取消检查按会话复用持有状态
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/routing
files:
  - agent_gateway/routing/protocol_runtime.py
  - tests/unit_tests/gateway/test_tui_request_correlation.py
designs: []
design_note: 仅在一次同步过滤中复用查询结果，不改变协议、会话归属或延迟取消策略。
---

# TUI 断连取消检查按会话复用持有状态

2026-12-23，Refs #121。首次记录断连取消清单的查询复用决策。

## 决策

TUI 窗口保留最近 256 个已应答请求和仍在途的请求。断连清理等待订阅注销后，
`_tui_disconnect` 在调度取消前调用 `unclaimed_tui_disconnect_keys`。当旧会话无人接管时，
二元键未命中还要遍历所有绑定查找三元键，同会话的每个请求都重复这一步。

仅在这次无等待的过滤中按会话 ID 记住 `_session_holder_open` 的结果，额外空间与涉及的不同会话数成正比。
保留请求逐项接管检查、短路、原顺序和重复键。下一次调用重新判断，避免长驻缓存跨越重连或切换。
每个不同的未命中会话仍可能扫描一次绑定表。

## 验证

Windows / Python 3.14，基线 `25f42ec81`，优先加载仓库锁定的 agent-core 和 agent-protocol 源码。
固定种子 121，1,000 组混合输入的两份返回列表与基线逐项一致，涵盖重复键、空会话、请求接管、
二元和三元绑定、关闭的连接及其他渠道。构造 2,000 条无关绑定、1 个无人接管的会话和同会话 257 个请求，
扫描由 258 次降为 1 次；同进程交替 11 轮，中位耗时 21.39 ms → 0.12 ms，仅计同步过滤，不代表端到端断连耗时。

运行 `tests/unit_tests/routing` 及 `gateway` 下的 TUI 请求关联、生命周期、CLI 处理、流取消、
出站目标解析、协议运行时业务边界和导入契约单测。基线 479 通过，候选 480 通过，均 4 项跳过
（未委托 TuiChannel 时不适用）。两者 pytest 退出码均为 0，退出时均出现运行时日志轮转 WinError 183。
未跑全仓或真实 TUI 与 AgentServer 联调。
