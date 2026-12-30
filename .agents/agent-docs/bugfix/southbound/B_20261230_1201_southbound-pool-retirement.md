---
id: B_20261230_1201_southbound-pool-retirement
title: 南向断开等待者取消后再次停机漏关连接
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/data]
files: [agent_gateway/southbound/data/connection_pool.py]
designs: [D-20261230-1155-southbound-pool-retirement]
---

# 南向断开等待者取消后再次停机漏关连接

## 现象与复现

Windows / Python 3.14，基线 `ce4c8f871`。本机 WebSocket 服务端发送 `connection.ack` 和一条推送。
经 `assemble_client` 分别装配个人和企业直连客户端。让推送处理器在 `finally` 中发出信号并等候放行：

1. 启动 `client.disconnect()`，等推送处理器进入退出阶段。在取消组取消并等候本次断开，在对照组不取消。
2. 启动第二次断开，给它一次调度机会，记录是否已经返回。放行处理器，等待尚未结束的断开。
3. 在测试服务端自行关闭前检查处理器是否退出、服务端连接是否关闭及客户端 `server_ready`。

两种装配各组各执行 5 次。下表为两种装配合计次数，非线上故障率。

| 版本与场景 | 第二次提前返回 | 推送完成退出 | 服务端连接关闭 | 客户端仍就绪 |
| --- | ---: | ---: | ---: | ---: |
| 基线正常 / 候选正常（各 10 次） | 0 | 10 | 10 | 0 |
| 基线取消 | 10 | 0 | 0 | 10 |
| 候选取消 | 0 | 10 | 10 | 0 |

## 根因与修复

池中条目已删除，`WebSocketConnection.disconnect` 也已把套接字移交给局部变量。外层取消沿
`gather` 传播到推送退出流程，导致后续关闭套接字和清除就绪状态都没执行。再次清空空池无法补救。
在建连接也有同类问题：工厂因条目撤销而进入回滚时，外层再取消会打断回滚。

按 [D-20261230-1155-southbound-pool-retirement](../../designs/active/D-20261230-1155-southbound-pool-retirement/design.md)
让池在等待取消后继续持有释放工作。仅保护底层关闭不够，取消可能发生在到达关闭调用之前。
也不能靠上层盲目重试，同一连接对象可能已被复用。将约束写回[固定客户端规约](../../specs/southbound/S_03_static-client.md)。
相关单测、范围及限制见[实施记录](../../features/F_20261230_1201_southbound-pool-retirement.md)。
