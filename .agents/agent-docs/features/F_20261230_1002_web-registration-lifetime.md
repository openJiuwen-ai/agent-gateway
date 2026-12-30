---
id: F_20261230_1002_web-registration-lifetime
title: Web 主连接从注册成功起统一收尾
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager/web]
files: [agent_gateway/channel_manager/web/web_connect.py, tests/unit_tests/channel/test_web_revocation_gate.py]
designs: [D-20261230-0956-web-registration-lifetime]
---

# Web 主连接从注册成功起统一收尾

## 关联依据与决策

2026-12-30，Refs #121。落实 [D-20261230-0956-web-registration-lifetime](../designs/active/D-20261230-0956-web-registration-lifetime/design.md)，无设计偏差。此次解决注册后的退出责任，沿用 [账户吊销规约](../specs/agentos/S_02_auth_revocation_subscription.md) 4.2a、4.2b，不替代吊销策略。故障证据见 [B_20261230_1002_web-registration-lifetime](../bugfix/channel_manager/web/B_20261230_1002_web-registration-lifetime.md)。

`WebChannel._connection_handler` 从注册返回起负责收尾。三个拒绝分支只给出关闭码和原因；不再各自注销。成功登记时保存本次取得的 UUID，派发仍用连接属性。先释放登记和脱敏流，再通过原有 `unregister_ws` 排空写任务、保存重连关系，最后按拒绝结果关闭，或为已上报的连接执行断连通知。逐个等待点补偿会让每个新增钩子重复判断哪些资源已取得，故未采用。

`_serve_web_messages` 保留原钩子、消息循环的异常边界和排空时限。`_notify_web_disconnect` 保留会话核对及断连钩子，不释放仍可能在写文件的后端任务忙标记。正常转发不增加逐帧操作。提前中断和拒绝也会调用一次 `drop_connection_streams`，按原实现遍历当前进程的脱敏流，只删除本连接的流；不在路由锁内进行。未测吞吐或延迟。

## 验证与限制

Windows，Python 3.14.0，pytest 9.1.1，按锁定源码使用 agent-core `386ec418` 与 security-mask `40cc6de2`。下列对照基于 `5b969c461` 和叠加本项实现、测试的工作树，测试参数 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rf`，路径相对 `tests/unit_tests/`。

| 范围 | 入口与结果 |
| --- | --- |
| V1、V2 | `channel/test_web_revocation_gate.py`：先仅加测试，13 通过、4 失败；修改后 17 通过。扩展拒绝还验证关闭前摘路由、只注销一次。 |
| V2 | 内存 ASGI 事件接入 Starlette `WebSocket` 和 `_serve_channel_websocket`，替换握手认证结果与连接策略。扩展拒绝、订阅不可用、账户失效、上报异常分别在注销后关闭 4003、1013、1008、1011；钩子取消不产生额外关闭帧。 |
| V3 | `ConnectionIndex` 和 `RevocationSubscription` 不启动外部订阅，模拟同 UUID、同会话两条连接，第二条停在连接钩子时取消。20 轮均只剩首条登记，首条收到欢迎帧并完成回显；最终索引、路由、队列为空，两条写任务均结束。 |
| 主回归 | `channel/test_web_{handshake_user_plane,revocation_gate,channel_ws_sessions,channel_dual_protocol,a4p_identity,proxy_revocation_gate}.py`、`gateway/test_{web_http_user_plane,enterprise_user_plane_entries,ag_ui_user_plane,web_connect_interrupt_synth,gateway_lazy_exports,application_assembly_contract}.py`、`enterprise/user_plane_auth`、`routing/test_base_ws_channel_{register,cancellation}.py`、`channel/test_base_ws_channel_outbound_queue.py`：基线 584 通过、1 失败，候选 588 通过、1 失败，唯一失败均为 `test_slow_connection_overloads_alone_and_is_closed_with_1013` 的快连接写出时序，独立处理于 !1479。 |
| 补充回归 | `gateway/extensions_v2/test_gateway_{transport_events,request}.py`、`gateway/test_{outbound_lifecycle,app_web_handlers}.py`、`extensions/test_agentos_auth_revocation_{connections,close}.py`：470 通过。 |
| 依赖检查 | `python scripts/check_no_jiuwenswarm_import.py --include-tests`：两侧均有 `workspace.py` 五项和 `test_channel_manager_file_fanout.py` 一项解析错误，未新增。 |

未改公开入口、协议或持久化格式。未跑全仓或真实 IAM、etcd、AgentServer 联调。清理自身被再次取消不在本次范围；注册、写任务、事件上报或钩子语义变更时重验以上路径。
