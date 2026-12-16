---
id: B_20261215_1125_scheduled_run_identity
title: 定时执行透传真实任务预算与会话绑定身份
type: B
author: alan_cheng
author_email: chengshuo5@huawei.com
modules: [agent_gateway/cron]
files: [agent_gateway/cron/scheduler.py, tests/unit_tests/gateway/test_cron_run_guard_metadata.py]
designs: []
design_note: 修复既有 Swarm cron_guard v1 契约的生产方缺口，用户已授权跨仓修复，不新增公开协议。
---

# 定时执行透传真实任务预算与会话绑定身份

## 现象与影响

任务设为 60 秒时，调度请求没有任务预算，AgentServer 只能采用默认预算；没有运行 token 时无法可信地隔离上次失败检查点。追踪 Gateway #425 与 Swarm #8454。

## 关联设计与当前契约

沿用当前 E2A cron 上下文和 Swarm v1 HMAC 契约，详见用户协议文档。仅为 cron 调度入口签名，不为普通交互赋予定时身份。

## 根因与修复决策

在分配执行会话之后统一构造 metadata，两份 cron 上下文共用任务的有效 timeout。可选共享密钥签名绑定 run/job/session；不新增反向 Swarm import，不变更存储模型或调度流程。无密钥兼容已有仅收紧行为；签名不是预算授权。

## 回归证据与适用范围

基于 develop 140d5359c：实际 `_on_wake` 的 agent/team × 有/无密钥四项，以及既有调度、REST identity 回归共 199 项通过。Swarm 独立环境安装候选非 editable wheel，真实 loopback WS 与 HTTP/SSE 测试由实际调度器发出 60 秒预算，使用服务端更严格的 0.2 秒上限验证 trusted 身份、唯一错误终态和持久台账 tripped。LLM 与会话分配辅助服务使用隔离替身；不宣称生产模型、远程数据库或 mTLS 部署验收。最初 WS 测试在发送后立即断开导致额外连接错误，修正服务端保持连接并断言唯一终态后重验。

## 防错模式与资料同步

生产方在分配最终 session 后建立身份，预算沿实际任务配置，跨协议验证消费者重建而非仅比较 envelope。中英文 E2A 协议同步共享密钥配置、无密钥降级和签名边界。

## 遗留与后续

无本缺陷遗留；Swarm 正式依赖须锁定本分支已推送 SHA。生产链路鉴权与远程检查点后端不属于本补丁新增能力。
