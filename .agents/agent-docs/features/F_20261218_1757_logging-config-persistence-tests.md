---
id: F_20261218_1757_logging-config-persistence-tests
title: 补充个人版日志配置持久化与运行时通知测试
type: F
author: haidiniao
author_email: haidiniao@126.com
modules:
  - agent_gateway/config/logging
files:
  - tests/unit_tests/gateway/test_logging_config_persistence.py
designs: []
design_note: 仅补充测试，沿用现有配置入口与存储装配，无实现改动。
---

# 补充个人版日志配置持久化与运行时通知测试

2026-12-18，Refs #365。个人版日志配置通过配置入口写入真实 YAML 文件，并同步通知运行时。
现有测试未覆盖落盘内容、相邻配置保留及持久化失败时不通知运行时的行为。

## 决策

用临时 `config.yaml` 与 `build_gateway_store_registry` 装配真实文件后端，通过
`set_logging_config_repository` 注入 `LoggingConfigRepository`，并将
`apply_logging_config_payload` 替换为记录调用参数的列表，独立核对写入文件与通知参数。

覆盖合并字段过滤与保留相邻配置、缺失 `logging` 段时创建该段、非法输入不改文件且不通知，
以及让 `update` 抛出 `StorageUnavailableError` 时文件不变且运行时未收到通知。
YAML 段可能把级别放在目录分组里，因此运行时收到的是重载通知（`None`），
不启动真实进程日志级别切换，只验证配置层到运行时通知接口的契约。

## 验证

- Windows / Python 3.13.14，项目 `.venv`（pytest 9.2.0），在分支
  `feature/365-logging-config-persistence` 执行
  `python -m pytest tests/unit_tests/gateway/test_logging_config_persistence.py --no-cov -q`，
  7 项通过。
- 覆盖字段过滤、保留相邻配置、缺失段创建、非法输入及注入持久化错误时运行时未收到通知。
  未验证真实进程日志级别生效，运行时应用逻辑仍由原有测试覆盖。
