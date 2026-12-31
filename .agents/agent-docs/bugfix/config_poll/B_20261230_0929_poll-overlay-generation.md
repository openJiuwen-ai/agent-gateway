---
id: B_20261230_0929_poll-overlay-generation
title: 空轮询漏掉冷加载后的删除且旧结果覆盖本机审计和脱敏配置
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules: [config_poll, channel_manager/web, enterprise/capabilities/audit]
files:
  - agent_gateway/config_poll/syncer.py
  - agent_gateway/config_poll/appliers.py
  - tests/unit_tests/gateway/test_config_poll_overlays.py
designs: [D-20261230-0919-poll-overlay-generation]
---

# 空轮询漏掉冷加载后的删除且旧结果覆盖本机审计和脱敏配置

## 现象与根因

企业启动先应用库配置，再启动轮询。默认空快照无法表示冷加载过的配置，后续读空仍可能维持审计写出
或保留关闭网页脱敏的指令。管理面删除已在本机生效时，尚未返回的旧行也能重新打开审计、关闭脱敏。
库中 `id:revision` 不反映本机发布，单看启用开关则无法区分内容不同的两次下发。

## 回归与限制

2026-12-30，`4bef5b0c3` 上先加入四项差异测试，均复现错误。按[实施记录](../../features/F_20261230_0929_poll-overlay-generation.md)
核对本机版本后均通过。使用真实 `ConfigPollSyncer.run_once`、管理面删除、审计闸门和 Web 出站帧，
替换仓储、存储和审计管理器，在查询返回前执行本机变更：

- 冷加载后读失败保留原值，随后读空关闭审计，网页恢复文件规则；稳定空表不反复应用。
- 旧行不能撤销本机删除，旧空结果不能清除同开关的新正文。下轮稳定读仍可生效，未变的库行也可纠正本机替换。
- 单独隔离网页表，用临时 `config.yaml` 匹配 `SECRET`。基线在冷加载关闭指令后连续读空仍出原文，
  本机删除后迟到的旧行再次使原文可见；候选两处均输出 `SE＊＊＊＊`，原始帧不变。

第五项验证失败恢复：审计管理器首次应用抛错，闸门仍关闭，下一轮相同版本成功开启。同期网页已开始的
`chat.delta` 先输出 `waiting `，切换为关闭后仍只补发一次 `SEC`，新帧使用新设置。
测试验证进程内行为，不代表外部审计落盘或真实多副本的传播时延。
