---
id: F_20261223_1332_tui-forward-method-sets
title: TUI 用纯转发清单和本地处理例外构造转发集合
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/tui
files:
  - agent_gateway/channel_manager/tui/tui_connect.py
  - tests/unit_tests/gateway/test_cli_channel_handlers.py
designs: []
design_note: 只调整 TUI 模块内两个既有常量的构造方式，版别、转发与本地响应契约不变。
---

# TUI 用纯转发清单和本地处理例外构造转发集合

2026-12-23，Refs #121。首次记录 TUI 两份转发集合的维护方式。

## 决策

`build_cli_route_binding` 把两份集合交给协议运行时。原先每个纯转发方法都要登记两次，
两处还要分别排除个人版不可用的团队控制方法。现在 `CLI_FORWARD_NO_LOCAL_HANDLER_METHODS`
保留完整的纯转发清单并执行一次版别过滤，再并入五个聊天方法和 `history.get` 得到
`CLI_FORWARD_REQ_METHODS`。六个方法转发后仍走已注册的本地处理器。

两份常量仍为 `frozenset`。不按本地注册表动态推断转发权限，也不与 Web 共用清单，
例如 `command.compact.status` 仍不在 TUI 的两份集合里。

## 验证

Windows / Python 3.14，基线 `25f42ec81`，优先加载仓库锁定的 agent-core 和 agent-protocol 源码。
在两个独立解释器中分别选择个人版与企业版，逐项对照基线和候选的两个常量及类型，完全一致。
个人版全部转发 / 纯转发 134 / 128，均排除七个团队控制方法；企业版 141 / 135，均包含七个。

原实现带增强断言的 CLI 处理器单测 40 通过。候选运行 CLI 处理器、TUI 请求关联、生命周期、
BTW 和模式转发、KV 缓存会话生命周期、compact 状态及协议运行时业务边界，284 通过、4 跳过
（未委托 TuiChannel 时不适用）。绑定测试核实集合差集和安装后的六个处理器。
未跑全仓或外部 TUI 与 AgentServer 联调。
