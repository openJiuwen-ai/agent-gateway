---
id: F_20261222_2134_tui-dispatched-user-id
title: TUI 本地方法统一使用分发时的用户身份
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/tui, agent_gateway/common, agent_gateway/routing]
files:
  - agent_gateway/channel_manager/tui/tui_connect.py
  - agent_gateway/common/request_identity.py
  - agent_gateway/routing/protocol_runtime.py
  - tests/unit_tests/gateway/test_channel_dispatch_contracts.py
  - tests/unit_tests/gateway/test_inbound_identity_projection.py
designs: []
design_note: 沿用现有本地方法分发契约，未改变握手、公开协议或任务归属规则。
---

# TUI 本地方法统一使用分发时的用户身份

2026-12-22，Refs #121。沿用 !1143 中 `hooks.list` 的做法：`ProtocolRuntime` 在请求分发时
去掉连接身份的首尾空白，将空值归为 `None`，再向声明 `user_id` 的本地方法传入该值。
`None` 也是有效的分发结果。回读 WebSocket 会把纯空白重新当作身份，异步任务还可能读到请求之后的值。

本地方法直接使用注入值，`tui.disconnect` 的延迟和即时清理也接收该参数。Cron 列表复用
`_cron_lookup_ids`，仍然只在没有连接身份时使用请求中的用户；更新任务时按同一组条件查询和写入。
物理断线回调没有请求上下文，使用与请求分发相同的连接身份读取函数。未修改出站连接筛选或认证逻辑。

## 验证

- Windows、Python 3.14，基线 `bf6309cd7`，使用锁定的 agent-core `c08d6f8a5` 和 agent-protocol
  `3d70ab8a9`。`python -m pytest --no-cov tests/unit_tests/gateway/test_channel_dispatch_contracts.py`
  在原实现上 3 项失败（心跳创建及两条主动退出清理路径收到原始空白），修改后 7 项通过。
- 扩展到 TUI、CLI、协议运行时、ACP、Cron、心跳、HarmonyOS 和 E2A 代理相关单测，合计 585 项通过，
  8 项因平台、符号链接或通道委托条件跳过。
- 从 `_handle_raw_message` 输入带首尾空格、纯空白和无身份的请求，核对会话创建、项目重绑、
  HarmonyOS 两种初始化、模型命令、第三方 Agent 列表及切换的下游参数，21 组通过。
  使用模拟客户端和控制器，未对接真实 AgentServer。

## 2026-12-23 异常断线清理

检视 !1214 时发现，直接读取连接属性会把原始空白传给取消流程。`34952959f` 在 `_tui_disconnect` 首次
`await` 前调用 `ProtocolRuntime._connection_user_id`，延迟和即时清理共用该结果。清理前仍重新
检查会话是否已被其他连接接管。

从 `_teardown_connection(normal_close=False)` 验证两条清理路径：`" owner "` 归为 `"owner"`，
纯空白归为 `None`。新增 4 项在 `210aa3e08` 上均失败，修复后均通过。分发、断线、重连、
流取消、认证及协议运行时相关回归共 414 项通过，4 项因通道委托条件跳过。

## 2026-12-23 共享连接身份读取

为避免 TUI 依赖 `ProtocolRuntime` 的私有方法，将读取规则移到 `common.request_identity.read_gateway_user_id`。
请求分发、重连校验、窗口筛选、会话绑定和物理断线清理共用该函数。断线仍在首次 `await` 前取值；
有请求上下文的本地方法仍只使用分发时注入的 `user_id`。

在 `34952959f` 上应用本次修改后，`test_inbound_identity_projection.py` 新增的 6 组契约测试均通过：
去除首尾空白，纯空白、空串、`None` 和属性缺失均返回 `None`，数值 `0` 保留为 `"0"`。
使用上述环境运行身份投影、TUI/ACP 分发、断线重连、生命周期、流取消、运行时导入和 AgentOS 认证等
13 个单测文件，共 594 项通过，4 项因通道委托条件跳过。
