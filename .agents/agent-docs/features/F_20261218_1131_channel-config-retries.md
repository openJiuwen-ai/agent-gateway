---
id: F_20261218_1131_channel-config-retries
title: 渠道配置写入共用版本冲突重试流程
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/config/channel
files:
  - agent_gateway/config/channel/repository.py
  - tests/unit_tests/config/channel/test_channel_config_edits.py
designs: []
design_note: 单模块重构，保持渠道配置接口、存储格式和版本冲突规则。
---

# 渠道配置写入共用版本冲突重试流程

2026-12-18，Refs #121。渠道配置仓库的五种常规编辑分别维护读行、复制配置和
重试流程。版本冲突后，重试既要重新计算配置内容，也要使用新行的名称、状态、
机器人标识及版本号。本次按现有 `storage.revision` 和渠道编解码器的约定统一实现。

## 决策

`_edit_latest` 在每次尝试内重新读取，浅复制配置体，通过 `dataclasses.replace`
保留同次读取的行元数据，再交给具体编辑操作。重试次数与异常处理沿用
`retry_on_revision_conflict`。绑定编辑、顶层合并、子段更新、应用字段和小艺运行时
更新都在这个范围内完成各自的判断与写入。

不统一跳过等值写入：绑定编辑未变化时直接返回，而匹配到应用时仍需执行写入。
清理旧字段的替换操作保留独立流程，因为它需要区分缺行、YAML 删除重建与按版本更新。
本次未改变已有存储契约，无单独的渠道配置 spec 需要更新。

## 验证

- Windows / Python 3.14，基线 `f5ceefc8f` 和候选均通过 7 个新增用例。
  通过真实仓库入口与 `DbRowChannelCodec`、模拟存储冲突验证五种编辑保留并发写入的
  字段与新版本、目标应用已删除时停止写入，以及等值编辑的差异。
- `pytest --no-cov` 运行 `tests/unit_tests/config/channel/test_channel_config_edits.py`
  和 `tests/unit_tests/gateway/` 下的 `test_channel_config_yaml.py`、
  `test_config_poll_revision.py`、`test_config_repository_order3.py`、
  `test_persistent_bindings.py`、`test_persistent_web_bindings.py`，85 项通过。
  将分支快进至 `f466c28c1` 后以相同命令复测，结果一致。
  覆盖本地 YAML 与 SQLite，未连接外部企业数据库。
- `test_only_matching_original_session_file_can_be_delivered` 创建目录符号链接时报
  `WinError 1314`，未修改的基线在同一行复现。该项需在允许创建符号链接的环境中重验。
