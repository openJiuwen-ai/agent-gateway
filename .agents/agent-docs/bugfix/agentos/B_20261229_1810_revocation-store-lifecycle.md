---
id: B_20261229_1810_revocation-store-lifecycle
title: AgentOS 吊销订阅停止后快照客户端未关闭
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [extensions/agentos]
files:
  - agent_gateway/extensions/agentos/auth_revocation/assembly.py
  - tests/unit_tests/extensions/test_agentos_auth_revocation_assembly.py
designs: [D-20261229-1759-revocation-store-lifecycle]
design_note: null
---

# AgentOS 吊销订阅停止后快照客户端未关闭

## 现象与影响

一体机启用吊销订阅，首次快照已分配 HTTP 客户端。基线 `69a7830fe` 上，工厂装配后首次读取
失败再恢复并停止，或持续失败至启动超时，`httpx.AsyncClient.is_closed` 均为假。运行时没有
主动释放快照连接池；这不表示每条连接都将永久存活。

## 关联设计与当前契约

[设计方案 A](../../designs/active/D-20261229-1759-revocation-store-lifecycle/design.md)与
[订阅规约 4.2h](../../specs/agentos/S_02_auth_revocation_subscription.md)：只关闭装配自建的存储。

## 根因与修复决策

每轮退出关闭的是 Watch 响应。跨轮快照使用另一个客户端，订阅只借用存储，运行时原先也没有
登记其清理责任。按创建路径登记可避免误关共享 KV；按轮关闭则会破坏重连复用。
关闭后再次读取会惰性分配客户端，因此停止开始后也要拦住迟到的读取和开流。

## 回归证据与适用范围

2026-12-29，Windows、Python 3.14.0，`test_owned_store_releases_the_snapshot_client_only_at_shutdown`
两个分支由失败转为通过。真实本机 HTTP 服务在两个场景均读到 EOF；使用模拟 Watch。
完整对照、三个既有超时和依赖差异见[实施记录](../../features/F_20261229_1810_revocation-store-lifecycle.md)。

## 防错模式与资料同步

在装配处明确谁创建、谁关闭，以及按轮还是跨轮持有。分别检查提前回滚、正常停机、重复停止和
外部借用，不以 Watch 退出代替客户端释放证据。已写入订阅规约及中英文架构说明。

## 遗留与后续

未在真实 etcd 上测量连接数。关闭超时记录告警，不保证事件循环退出前任务完成。
