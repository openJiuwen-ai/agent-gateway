---
id: D-20261229-1840-channel-config-rollback
title: 渠道配置回调失败时按写入范围回滚设计方案
slug: channel-config-rollback
status: in-development
stage: active
author: mingo007
author_email: maoqiming1@huawei.com
reviewers: []
created: 2026-12-29
updated: 2026-12-29
approved-date: 2026-12-29
domain: channel
modules: [channel_manager]
tags: [configuration, rollback]
scope: 单个 ChannelManager 在一个事件循环内的配置写入、通知及回滚
type: D
files: []
---

# 渠道配置回调失败时按写入范围回滚设计方案

## 1. 背景、目标与范围

用户在 Web 保存 Telegram 配置，网关等待渠道构造。此时另一请求可以成功保存 Discord。
若 Telegram 构造失败，`ChannelManager.set_conf` 会把整个配置字典换回旧值，导致 Discord
刚保存的配置在内存中消失。旧入口 `set_config` 也会整表回退。版本号仍递增，启动重试不能修复丢失的写入。

目标是让每个回调只能撤销自己的写入。保留配置先可见、回调再按最新值装配的顺序，
不串行化渠道保存，不把文件写入、网络请求或实例启停纳入内存事务。

## 2. 约束与取舍

`OptionalChannels._apply_channel_config` 会在首个等待前原地归一化配置，再逐族持锁读取
`get_conf_section`。启动及自动重试用同步的 `commit_conf_snapshot`，不能等待异步写锁。
`get_conf_revision` 统计写入尝试，失败也不能回退。仅考虑既有单事件循环模型，无待决依赖。

| 方案 | 取舍 |
| --- | --- |
| A：管理器按渠道保留待定写入的前值 | 采用。按发布顺序处理乱序结果，只在重叠写入时需要寻找同渠道的相邻记录。 |
| B：锁住整个配置回调 | 一个慢渠道会挡住其他渠道，无法兼容同步提交及回调中的嵌套写入。 |
| C：只校验当前版本号 | 先写 A 再写 B，A 先失败、B 后失败时，B 保存的前值仍是失败的 A。 |

## 3. 详细设计

`agent_gateway/channel_manager/channel_manager.py::ChannelManager` 仍是配置与版本号的唯一维护者。
`_config` 是可见快照，回滚记录只保存本次覆盖的各段前值，用独立标志区分缺段与空字典。
各记录按身份区分，即使两次写入内容相同。登记、发布与处理结果在各自的同步区间内完成。

| 既有入口，签名不变 | 写入及回滚范围 |
| --- | --- |
| `async set_conf(channel_id, new_conf)` | 单段。普通异常仍标记该渠道下次强制重启并原样抛出。 |
| `async set_config(new_conf)` | 整体替换。对原、新快照的字符串键递增版本；回滚范围还包括被更早待定删除暂时隐藏的键，防止其重新出现。 |
| `commit_conf_snapshot(sections)` | 按传入键同步提交，立即使这些键的旧回滚记录失效，返回对应版本，不触发回调。 |

两种异步入口共用一次通知和收尾。成功后移除本次及更早的同渠道记录，不重放旧值。
保留现有 `CancelledError` 等非 `Exception` 中断语义：传播中断，清理记录，不撤销可见写入。
普通异常只处理仍有效的记录：无后继则在最新快照恢复该段，有后继则把前值交给直接后继。
已经被后续成功写入覆盖的记录不再生效。最后一条记录退出后移除该渠道的临时状态。

```mermaid
sequenceDiagram
    participant A as 保存 A
    participant M as ChannelManager
    participant B as 保存 B
    A->>M: 写入同一渠道 A，前值为原配置
    M-->>A: 回调等待
    B->>M: 写入 B，前值为 A
    A->>M: 回调失败
    M->>M: B 仍可见，把 B 的前值改为原配置
    alt B 失败
        B->>M: 回调失败
        M->>M: 恢复原配置
    else B 成功
        B->>M: 回调成功
        M->>M: 保留 B
    end
```

## 4. 影响面与兼容

只调整管理器的配置写路径及其测试。Web 通用保存、持久绑定、WeLink 以及启动重试沿用原入口。
不改协议、存储、版本计数、渠道锁或预热规则，无数据迁移。补充管理器规约、开发说明和故障记录；
原挂载决策 [F_20261221_1052_channel-mount-declarations](../../../features/F_20261221_1052_channel-mount-declarations.md)
仍适用。一个开发单元即可回退。

## 5. 验证设计与通过条件

- V1：用事件阻塞一个渠道的工厂，经真实管理器和可选渠道回调启用另一渠道，再放行失败。
  后者的读回配置、注册实例及后续无关保存均应正常，前者报错并可再次触发重建。
- V2：同渠道多个异步写入乱序完成，含连续失败、较新成功、取消及等值写入。
  比对每一步可见值与版本；失败值不能因后继回退而恢复。
- V3：全量替换交错局部保存、同步提交及连续删除；验证缺段、空段、回调次数和版本不倒退。
- V4：运行相邻装配、渠道绑定和配置测试，核对依赖边界；失败使用相同环境对照基线。

## 6. 已知限制与确认依据

回调仍可见尚未完成的写入。内存回滚不承诺补偿已发生的渠道副作用，也不解决外部文件的并发写入。
只在配置变更时保留前值引用，保留时间受未完成回调影响；不记录配置原文。

2026-12-29：按用户对后续重构方案的持续同意采用方案 A，交由开发验证 V1 至 V4。
未进行独立人工评审。
