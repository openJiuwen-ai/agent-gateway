---
id: B_20261226_1959_managed-stream-release
title: 托管路由提前关流时实例引用先于请求队列释放
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/managed]
files:
  - agent_gateway/southbound/orchestration/managed/client.py
  - tests/unit_tests/extensions/test_adx_router_network.py
designs: []
design_note: 在托管路由内落实既有请求资源边界，不修改连接池、实例回收策略或传输协议。
---

# 托管路由提前关流时实例引用先于请求队列释放

## 现象与影响

两个请求复用同一条 WebSocket 连接，各读一帧后关闭第一个流。基线在归还第一个实例引用时，
连接仍登记着两个响应队列。最后一个引用归还后，实例也可能被视为空闲，而对应请求的清理尚未完成。

## 根因与修复决策

`ManagedAgentClient._send_request_stream_native` 用 `async for` 转发响应，在 `yield` 处收到外层关闭信号时，
没有等待数据面流执行清理。实例引用由外层 `finally` 直接归还，队列的移除依赖后续异步生成器终结。

托管客户端先等待本次数据面流的 `aclose()`，再由原有 `finally` 归还实例引用。构造和消费流仍沿用原来的
网络异常处理，关闭错误不作为新的发送失败处理。仅支持异步迭代的注入客户端仍可使用。
请求队列仍由连接管理，路由不直接操作队列，也不关闭共享连接。见[托管客户端规约](../../specs/southbound/S_02_adx-managed-client.md)。

## 回归证据与适用范围

- `test_adx_router_network.py` 通过本地 WSS 代理观察 `release` 入口。基线首次归还时仍有 `first`、`second`
  两个队列；修复后仅余 `second`，第二个流可继续读取，实例引用从 2 降至 1，再归零。随后单次请求复用同一连接。
- 在临时工作区注入普通异步迭代器、同步构造错误、提前关闭、等待下一帧时取消及关闭抛错。后三种情况下，
  流清理时引用仍为 1；五种情况下最终引用均归零，实例保持就绪。
- Windows、Python 3.14.0，托管路由、实例管理、连接池、分发、追踪与渠道同步等 10 个测试文件：
  基线 `0aca99c8d` 通过 549 项，修复后通过 550 项。两侧均有 5 项因缺少符号链接权限失败（WinError 1314）。
  未连接真实 ADX 集群或 AgentServer。
- 迁移至 `ManagedAgentClient` 后，在 `2d7856b6a` 上复测 `test_adx_router_network.py`、
  `test_adx_trace_chain.py` 和 `test_control_plane_trace_sampling.py`。基线 126 项通过，修复后 127 项通过。
  单独用基线客户端运行新增的双流用例，首次归还时仍有两个队列，未通过断言。
