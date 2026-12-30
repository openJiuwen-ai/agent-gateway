---
id: F_20261230_1017_ws-writer-drain-lifetime
title: WebSocket 写任务与队列在取消时成对回收
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [routing]
files: [agent_gateway/routing/base_ws_channel.py, tests/unit_tests/routing/test_base_ws_channel_cancellation.py]
designs: [D-20261230-1010-ws-writer-drain-lifetime]
---

# WebSocket 写任务与队列在取消时成对回收

## 决策与边界

2026-12-30，Refs #121。落实 [D-20261230-1010-ws-writer-drain-lifetime](../designs/active/D-20261230-1010-ws-writer-drain-lifetime/design.md)，无方向偏差。补齐基类的资源释放责任，不替代 Web 预算接纳与过载策略。取消时序见 [故障记录](../bugfix/routing/B_20261230_1017_ws-writer-drain-lifetime.md)。

`register_ws` 仍同时创建任务和队列。单连接注销先摘路由，锁外投递退出哨兵，五秒内等待写任务；不直接等待可能被停机取消的子任务。批量停机取得快照后统一取消和等待仍在运行的任务。已结束的任务只清登记，避免把旧循环的任务交给新循环等待。两条路径都通过 `finally` 中的 `_discard_writer` 核对任务身份并连续删除两项。停机结算剩余追踪时跳过仍有新写任务的连接。

单次排空增加一个聚合等待；停机快照、待取消列表和等待结果的空间随连接数线性增长。未改变首帧、逐帧入队、序列化、发送或路由锁范围，未测吞吐。

## 验证与限制

Windows，Python 3.14.0，pytest 9.1.1，agent-core `386ec418`、security-mask `40cc6de2` 锁定源码。`python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rf`，单测路径相对 `tests/unit_tests/`。

| 验证 | 入口与结果 |
| --- | --- |
| V1、V2 | `routing/test_base_ws_channel_cancellation.py` 在 `cec0a160c` 先只改取消场景，2 通过、4 失败；实现并增加满队列超时与旧循环回归后 8 通过。 |
| V1、V3 | 用 `make_web_channel`、`_Peer`、`_Operation` 实际登记两条连接，阻塞一条发送 `chat.final`，分别取消注销、取消写任务、停机或放行。普通队列与预算缓冲各场景 20 轮，共 160 轮通过。仅调用方取消向上传播，正常末帧写出，非停机时另一连接可发，重复收尾后任务、队列、追踪清空。 |
| V3 | 依次运行 `routing/`、`channel/test_{base_ws_channel_outbound_queue,web_revocation_gate,web_channel_dual_protocol}.py`、`gateway/test_{outbound_lifecycle,message_trace_pipeline,web_trace,web_mode_forwarding,gateway_telemetry,application_assembly_contract}.py`、`tests/integration/gateway/test_listener_tls.py`。`cec0a160c` 基线 339 通过、2 失败，初版候选 343 通过、2 失败。快连接断言在记录终帧前读取，WSS 停机在写任务清理之前关闭旧循环上的扩展 CLI 失败。单跑 TLS 两侧均 11 通过。`236278015` 干净基线仍为相同两项失败。 |
| 依赖 | `python scripts/check_no_jiuwenswarm_import.py --include-tests` 两侧均报告 `workspace.py` 五项及 `test_channel_manager_file_fanout.py` 一项解析错误，未新增。 |

未跑全仓或外部 AgentServer。依赖传输配合取消，不支持跨循环运行中的写任务。未改变协议或公开 API。队列退出、追踪结算、连接注册或停机顺序变化时重验。
