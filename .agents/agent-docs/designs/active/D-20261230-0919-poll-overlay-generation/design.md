---
id: D-20261230-0919-poll-overlay-generation
title: 审计与网页脱敏轮询核对本机配置版本设计方案
slug: poll-overlay-generation
stage: active
status: in-development
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-30
updated: 2026-12-30
approved-date: 2026-12-30
domain: enterprise
modules: [config_poll, channel_manager/web, enterprise/capabilities/audit]
scope: 共享库轮询与已生效的审计写出、网页脱敏配置之间的交接
type: D
files: []
---

# 审计与网页脱敏轮询核对本机配置版本设计方案

## 背景与范围

企业版 `start_gateway_storage` 在启动轮询前冷加载审计和内容脱敏配置。管理面也可在本机直接热更新这两类配置。
如果冷加载后另一副本删行，首次轮询把空结果当成没有变化；如果本机在轮询取数期间已经删除配置，
晚返回的旧行又会覆盖删除结果。前者可长期保留管理端的关闭脱敏指令，后者可重新打开已关闭的审计写出。

目标是让已有读取结果仅在本机配置未被替换时生效，并使下一次稳定轮询能恢复库中状态。
不改[处理器注册顺序](../../../features/F_20261224_1947_config-poll-table-order.md)、管理面协议、
数据库、审计事件、脱敏算法、历史存储或已开始的流。没有待定的接口或迁移依赖。

## 方案与取舍

方案 A 让两个生效入口各自报告本机版本和是否持有管理端配置。版本只判断异步读期间配置是否被替换，
不与库的 revision 比大小。同步器把成功应用后的版本与表快照一起使用，不保存规则、审计正文或连接。

```mermaid
sequenceDiagram
    participant P as 轮询同步器
    participant C as 脱敏配置或审计闸门
    participant DB as Gateway 库
    participant M as 管理面
    P->>C: 读本机版本
    P->>DB: 异步查询
    M->>DB: 写入或删除
    M->>C: 应用成功，版本变化
    DB-->>P: 迟到的旧快照
    P->>C: 复核版本
    Note over P: 已变化，不应用，不记为已同步
    P->>DB: 下一轮重读
    DB-->>P: 权威结果
    P->>C: 若稳定且需对齐，调用现有处理器
    P->>C: 记录应用后的本机版本
```

方案 B 每轮无条件应用会反复配置审计管理器和失效脱敏缓存，且仍可能应用旧结果。
仅比较开关也不足以区分两次均为开启的不同规则。复用现有同步生效点，无需管理面等待轮询读库。

## 详细设计

1. `channel_manager.web.sensitive_mask.content_masking_state() -> tuple[int, bool]` 返回已有配置代数与
   `_ENTERPRISE_AUTHORITATIVE`，不读取文件。管理端明确下发 disabled 仍有覆盖；删行才回退 `config.yaml`。
   配置失效不清除既有流的缓冲。`enterprise.capabilities.audit.audit_gate.audit_config_state() -> tuple[int, bool]`
   返回审计配置代数和写出状态。现有 `set_audit_config_enabled(enabled: bool) -> None` 每次调用均递增代数，
   包括同值设置。`apply_audit_log_config_payload` 仍在管理器应用成功后才调用它。
2. `config_poll.appliers.local_overlay_state(table: str) -> tuple[int, bool] | None` 在处理对应表时
   惰性读取状态。未接入的表返回 `None`，不改变其空表语义，尤其不提前清除内置日志脱敏规则。
3. `ConfigPollSyncer` 在 `async _sync_table(self, table: str, apply_fn) -> None` 内读库前后核对状态。
   状态变化则跳过该表，其他表继续。行快照未变时，若本机仍是上次成功应用的版本，或库为空且本机没有覆盖，则跳过；
   否则需要对齐，包括首次读到空表但冷加载配置仍在的情况。成功返回后才保存表快照和应用后的本机状态。
4. 读失败不清空本机，应用异常不推进快照，取消沿原路径传播。该机制依赖两个处理器在检查后同步完成发布，
   不对其他线程、并发写事务或已经出站的帧提供回滚。后续跨副本变更仍由稳定轮询发现。

## 验收与限制

在存储替身中控制返回前的管理面动作，检查 Web 出站展示副本和审计写出闸门，不以同步器内部字典作为预期。

| 验证操作 | 通过条件 |
| --- | --- |
| 冷加载后删行，轮询先报错再成功读空 | 失败保留原值，恢复后新帧按文件脱敏，审计停止写出 |
| 读取旧行期间完成本机删除，或读取空表期间完成本机下发 | 迟到结果不能覆盖本机状态，下轮稳定结果能生效 |
| 两轮间本机被替换，库的行版本不变 | 能再次对齐；之后稳定轮询不重复失效缓存或重配审计 |
| 开关相同但内容变化、规则跨帧、无企业库装配 | 区分同值发布，保留既有流处理和未启用路径的依赖边界 |

不引入新的逐帧工作或存储请求。失败后的恢复单位是一次轮询，不保证跨副本瞬时一致。
无公开契约或用户配置变化；可整体回退本项。实施与故障证据由开发阶段维护。

## 确认与交接

2026-12-30：依据用户对持续重构后续方案的预授权采用 A，交由 `jw-dev` 实施；无独立人工评审记录。
