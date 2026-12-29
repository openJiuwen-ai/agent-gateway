---
id: F_20261218_1510_session-subscription-index
title: 共享会话按订阅编号和连接定位注销目标
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/routing
files:
  - agent_gateway/routing/session_sharing.py
  - tests/unit_tests/routing/test_session_subscription_cleanup.py
  - tests/unit_tests/gateway/test_session_live_dispatch.py
designs: []
design_note: 仅调整进程内订阅表的查找与清理方式，沿用现有注册、退出和投递契约。
---

# 共享会话按订阅编号和连接定位注销目标

2026-12-18，Refs #121。基线为 `develop` 的 `4b9db8494`。本次独立记录
`SessionSharingRegistry` 的内部索引决策。Web 断连行为沿用
[Web API 参考](../../../docs/zh/reference/gateway-web-api.md)。

## 背景与决策

Web 和 TUI 断连经 `MessageHandler.unregister_ws_subscriptions` 清理物理连接。
此前关闭一个窗口也会在锁内扫描所有会话、重建无关席位的订阅列表。按编号注销也需全表查找。

- 席位内用保留插入顺序的字典保存订阅，查询仍返回独立的列表快照。
  编号索引记录实际注册的逻辑会话与订阅，不依赖 `RoutingKey.session_id` 与注册参数相等。
  生成的短编号与存活订阅冲突时重新生成。
- 非空 WebSocket 编号映射到订阅编号集合。断连仅遍历该集合的快照，仍按路由渠道过滤。
  不用通用容器编号作为键，避免把同名 IM 群当成已断开的连接。
- 按编号注销、断连及按身份退出共用锁内删除逻辑，同步回收空席位、会话和连接索引。
  保留按身份退出逐条返回的次序，最后一条订阅移除后才释放席位。
- 额外索引占用与存活订阅数成正比的内存。按编号删除平均为常数时间，
  断连开销取决于同一连接编号下的订阅数。无范围限制的身份查询仍遍历订阅表。

## 验证

Windows、Python 3.14.0，使用仓库测试环境。最初五个新增测试在基线上两项通过，
两项触发全表遍历断言，一项复现短编号冲突。最终执行 `python -m pytest --no-cov -o log_cli=false -q`
并指定以下路径，共 61 项通过：

- `tests/unit_tests/routing/test_session_subscription_cleanup.py`
- `tests/unit_tests/gateway/` 下的 `test_join_exit_godview_container.py`、`test_join_validation.py`、
  `test_channel_manager_file_fanout.py`、`test_session_live_dispatch.py`、`test_fanout_origin_fallback.py`
- 同一目录下的 `test_app_web_handlers.py::test_web_disconnect_unregisters_physical_subscriptions`
  和 `test_cli_channel_handlers.py::test_tui_route_disconnect_unregisters_physical_subscriptions`

分发回归使用记录发送目标的渠道替身。三个 Web 窗口中间一个断开后，
其余两个按原顺序收到消息，飞书仍收一次。未连接外部 IM 或测量端到端延迟。

本机微基准关闭日志，每个无关会话各注册一条 Web GodView 订阅。每轮另注册一个目标窗口，
只计时该窗口的 `unregister_by_ws_id`，校验移除一条且其余会话数不变。
预热两轮后取 31 轮中位数：100 个无关会话由 22.7 降至 1.6 微秒；
5,000 个由 1,127.6 降至 1.4 微秒。数字仅供本机对照，回归测试不设耗时阈值。

## 2026-12-19：按发送者身份反查席位

Refs #121，基线 `2b2c7483c`。本次替代上文中无范围限制的身份查询仍需遍历订阅表的实现，
编号和连接索引、物理容器去重与分发规则不变。`MessageHandler.handle_message` 在每条消息入队前
查找发送者的席位，原先即使用户从未加入，也要遍历所有会话和席位。

- 用渠道、应用和用户组成的 `IdentityKey` 定位订阅编号，复用编号表中的逻辑会话和订阅。
  列表、字典等无法哈希的发送者字段单独按原值比较，避免误匹配同名字符串或阻止消息入队。
- 不直接按用户加入时间返回结果。用户可能晚加入一个更早创建的会话或席位，因此按会话、席位的
  创建顺序稳定排序该身份的订阅，同席位保留注册顺序。精确群聊优先，否则回退首个真实席位。
  `GodView` 不参与成员反查和退出前的席位校验，但按身份注销仍可移除它。
- 按编号、连接和身份注销共用锁内回收路径，空身份、空席位和空会话的索引随最后一条订阅删除。
  索引额外空间与存活订阅数成正比；同一身份拥有大量订阅时，取快照仍有排序开销。

Windows / Python 3.14，测试进程优先加载仓库指定的 `agent-core` 源码 `c08d6f8a5`。沿用上文的测试组合，
将第一项扩为整个 `tests/unit_tests/routing`，另加 `test_message_handler_mode.py` 和
`test_message_handler_stream_cancel.py`：基线 272 项通过，本分支 276 项通过。
固定随机种子 121，与基线逐步对照 5,000 次注册、查询、断连和注销，返回值及顺序一致，最终索引全部释放。
用模拟飞书消息经过 `handle_message` 验证入队结果：当前群聊席位、退出后的其他席位、全部退出后的原始会话均符合预期。

本机关闭日志，预置 3,000 个不同用户的无关订阅，最后注册一个目标用户。只计时 `resolve_member_by_user`，
预热两轮取 51 轮中位数。命中由 1,918.7 降至 1.0 微秒，未命中由 1,908.5 降至 0.5 微秒。
这是注册表查询耗时，未测真实 IM 端到端延迟。
