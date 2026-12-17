---
id: B_20261217_1449_e2a-delivery-trace
title: 一体机 E2A 投递缺少 Span 与沙箱续建串链
type: B
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound, extensions/adx, channel_manager, message_handler, telemetry]
files:
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_connect.py
  - agent_gateway/common/client/agent_client.py
  - agent_gateway/extensions/adx/control_adapter.py
  - agent_gateway/extensions/adx/router_client.py
  - agent_gateway/message_handler/message_handler.py
  - agent_gateway/southbound/control/managed.py
  - agent_gateway/southbound/data/websocket.py
  - agent_gateway/southbound/orchestration/managed/router.py
  - agent_gateway/telemetry.py
  - agent_gateway/trace_context.py
designs: []
design_note: "按现有 E2A 协议与 #414 回合 release/0.1.1 的 #954，沿用 develop 的南向接口和采样策略。"
---

# 一体机 E2A 投递缺少 Span 与沙箱续建串链

## 现象与影响

已采样的聊天请求有入口记录，无法单独看到等待写入 AgentServer 到收齐响应的耗时。ADX 握手或第三方 Web 代理转发的 `traceparent` 携带额外标志位时，下游可能丢弃父上下文。如果请求 A 创建沙箱后超时，请求 B 接手续建，B 的调用可能仍挂在 A 下面。

## 关联设计与当前契约

按 [E2A 协议](../../../../docs/zh/reference/e2a-protocol.md) 处理发送信封的 `traceparent`。沿用 #921 按操作采样、聚合 ADX 就绪轮询及文件请求的计时边界。

## 根因与修复决策

- 传输层只向入口记录事件。普通和流式投递现在共用请求作用域，在信封副本上注入 `gw.e2a.request` 的上下文。已有 `gw.agent.request` 的派生调用复用该 Span。投递与消息处理共用失败帧判定。
- 流式请求在首个完成帧交给调用者之前结束计时，保留尾帧接收窗口。写入前复核连接代次，清理时核对队列对象，避免断连后旧请求影响复用同一 ID 的新请求。
- 固化沙箱创建参数时不再捕获创建者的 Trace ID。新一轮创建和就绪检查取执行请求的上下文，保留运行时实例校验。握手按次注入，后台探活和预重连传递未采样上下文。
- `develop` 的消息标准化会为单条和拆分消息都创建副本。子任务只释放各自的引用，父循环却把子任务启动视为原始请求已交接，导致入口 Span 一直等到连接关闭。现由父循环标记原始请求派发完成，所有子任务和写回引用均释放后才结束入口 Span。续跑消息仍只释放自身引用。

## 回归证据与适用范围

对照 #921 合入 `f0a728c7c` 后的 `dddfd3023`，使用锁定依赖和 Python 3.11 在 Windows 上验证。重点覆盖 `test_gateway_transport_trace.py` 的断连换代、`test_gateway_message_trace.py` 的上下游父子关系以及 `test_adx_trace_chain.py` 的跨请求续建、握手和后台任务。

在对照版本上，5 个 `chat.send` 集成场景等待入口 Span 超时。所有写回引用释放后仍有 `producer_done=False`。将 `test_message_normalize_boundary.py` 的收尾断言换成实际生命周期检查后，普通和流式投递各自的单条、拆分两条测试在对照版本上全部复现。修复后 4 种组合均能等到最后一个写回引用释放再结束，5 个集成场景也通过。

## 防错模式与资料同步

共享连接和可恢复的创建流程都可能跨请求存活。追踪上下文应在实际调用时绑定，新增重试路径时应同时验证请求 A、B 的父 Span。已同步中英文 E2A 协议说明。

## 遗留与后续

本次仅验证 Gateway 分支，未在真实一体机上重跑。频道配置同步时序、Worker 内部追踪不在本次回合范围。
