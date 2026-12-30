---
id: F_20261221_2102_gateway-logging-rework
title: 网关日志
type: F
author: hh0205
author_email: huanghao206@huawei.com
modules:
  - agent_gateway/common
  - agent_gateway/config
  - agent_gateway/telemetry.py
files:
  - agent_gateway/app_gateway.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/common/debug_dump.py
  - agent_gateway/common/log_context.py
  - agent_gateway/common/logging_setup.py
  - agent_gateway/common/openjiuwen_logging.py
  - agent_gateway/common/paths.py
  - agent_gateway/config/logging/access.py
  - agent_gateway/config/logging/repository.py
  - agent_gateway/resources/config.yaml
  - agent_gateway/resources/config.agentos.yaml
  - agent_gateway/telemetry.py
  - tests/_support/contract_baselines/compatibility_logging.json
  - tests/unit_tests/common/test_log_context.py
  - tests/unit_tests/channel/test_web_channel_symphony_status.py
  - tests/unit_tests/gateway/test_log_levels.py
  - tests/unit_tests/gateway/test_log_location.py
  - tests/unit_tests/gateway/test_log_rotation.py
  - tests/unit_tests/gateway/test_logging_directory.py
designs: []
design_note: 网关与 JiuwenSwarm 使用相同的服务日志目录和消息关联字段。
---

# 网关日志

2026-12-21 21:02（UTC+8）

网关按服务目录写入日志。部署时可统一设置日志根目录，也可单独设置网关和 Runtime 的日志目录及各文件的输出级别。与 JiuwenSwarm 一起部署时，网关应用日志通过会话 ID 和请求 ID 关联同一条消息。

## 默认日志目录

以下路径相对于数据目录。

| 日志 | 默认位置 |
| --- | --- |
| 网关组件的轮转日志 | `logs/gateway/agent_gateway/` 下的 `gateway.log`、`channel.log`、`agent_server.log`、`full.log` 和 `permissions.log` |
| 与 JiuwenSwarm 一起部署时的网关应用日志 | `logs/gateway/gateway.log` |
| 前端用量与网关崩溃栈 | `logs/gateway/context_usage.jsonl`、`logs/gateway/faulthandler-gateway.log` |
| Runtime SDK 和 E2A 协议库日志 | `logs/gateway/runtime.log` |
| 异步任务现场快照 | `logs/async_dump/` |
| 兼容链接创建记录 | `logs/link_inventory.txt` |

网关组件日志位于网关服务目录的 `agent_gateway/` 子目录。异步快照和兼容链接记录跟随日志根目录。网关会在写入崩溃栈文件前创建父目录。

升级部署时，`.logs/` 和 `agent/.logs/` 中的日志保留在原有位置。业务数据迁入 `profile/`。企业版的日志保存在节点本地，只有业务数据进入共享存储。

## 日志配置

- 目录、级别和组件日志轮转均在 `logging` 段配置。网关优先读取 `config-gateway.yaml`，缺失的设置从共用的 `config/config.yaml` 补齐。级别配置中的同名映射按子项合并。
- 独立部署的组件日志读取 `max_bytes` 和 `backup_count`，分别默认为 20 MiB 和 20 份。归档以轮转时的机器本地时间命名，例如 `gateway_20261222_090000.log`。有同名归档时继续追加到当前文件，后续写入时重新判断是否轮转。清理只统计符合该命名格式的归档，已有 `.1`、`.2` 文件留在原处。联合部署时复用 JiuwenSwarm 的应用文件 handler。
- `logging.unified_dir` 设置日志根目录，`logging.gateway.dir` 可指定服务位置。自定义路径末尾按需补上 `gateway`。相对路径基于数据目录解析。目录首次使用时检查可写性，不可用时回退到默认位置并输出提示。路径设置按数据目录缓存，切换数据目录时重新读取。
- Gateway 启动时让 `openjiuwen_runtime` 和 `e2a` 共用一个文件处理器，直接写入网关服务目录下的 `runtime.log`。两类日志使用相同的文件级别、脱敏和轮转规则。轮转参数分别从 `logging.gateway` 和全局配置取值。原 `logs/runtime/openjiuwen_runtime.log` 可供查看历史记录。
- `AGENTOS_GATEWAY_LOG_DIR` 可以为网关组件的 `gateway.log` 指定目录。指定的目录不可写时使用默认位置。通过 `setup_gateway_logger(log_directory=...)` 可为整组组件日志指定独立目录。
- `level` 的默认值为 `INFO`。`console_level` 设置控制台级别，可由环境变量 `LOG_LEVEL` 覆盖。组件日志文件可以分别设定级别。使用网关自带模板部署时，可在共用的 `config.yaml` 设置日志级别。
- Gateway 的组件文件在 `gateway.files` 中配置。同一份配置缺少对应文件级别时，`agent_server.log` 和 `permissions.log` 读取旧 `server` 段里的同名级别，`runtime.log` 读取旧的 `runtime.openjiuwen_runtime`。`permissions.log` 未设置独立级别时跟随 `agent_server.log`。Runtime 未设置文件级别时依次采用 `gateway.level`、全局 `level`。
- 个人版按字段保存日志级别时，会保留已有级别项的位置、`unified_dir` 和各段的 `dir`。替换整个 `logging` 段时采用提交的配置，删除整个段时会一并删除目录设置。企业版将管理面下发的级别保存在数据库中，日志目录和独立的 `permissions` 级别从 YAML 配置读取。

## 启动与框架日志

入口模块加载时先配置控制台日志。Gateway 进入 `main()` 后挂载 Core 文件 handler，并在 SDK 和扩展首次获取 logger 前完成框架日志配置。网关优先加载 `config/logging.yaml`，内置配置将 openJiuwen 框架日志输出到控制台。使用默认 backend 输出到文件时，框架日志、网关组件日志和 Runtime SDK 日志直接在各自的当前文件上协调追加和轮转。Runtime 使用独立的文件 handler，初始化后应用配置的文件日志级别。

## 消息日志关联契约

`agent_gateway.common.log_context.current_log_ids()` 依次返回 `(session_id, request_id)`。值取自消息的 `session_id` 和 `id`，缺省值为空字符串。这一顺序是 JiuwenSwarm 写入日志关联列所依赖的接口。

网关通过 `telemetry.bind_message_trace()` 绑定当前消息的日志上下文。消息处理结束后恢复外层上下文，异常退出时也会恢复。处理期间创建的 asyncio 任务继承当前上下文，线程可以通过调用方传入的上下文读取两个 ID。启动、关闭和独立后台任务的关联列为空。JiuwenSwarm 通过 `current_log_ids()` 获取标识并填入应用日志的关联列。

## 验证范围

在 Windows 和 Python 3.11 环境验证了以下行为。

| 场景 | 结果 |
| --- | --- |
| 目录与迁移 | 从空数据目录启动，网关在服务目录内创建组件日志和崩溃栈文件。设定 `unified_dir` 后，兼容链接的创建记录写入指定目录，旧日志保留在原处。无法展开或包含非法字符的路径回退到默认目录 |
| 级别控制 | 共用配置设为 `level: WARNING`、`console_level: INFO` 时，组件 `gateway.log` 记录 WARNING 及以上日志，控制台仍输出 INFO。独立的 `permissions` 级别可启用 DEBUG。两种个人版 YAML 保存路径都保留已配置级别的位置和目录设置，重读时优先采用同一份配置里的 `gateway.files` |
| 框架日志 | 内置配置下，网关启动时没有在工作目录生成 SDK 日志文件 |
| 请求关联 | 与 JiuwenSwarm 一起运行时，消息处理期间的日志关联列包含会话 ID 和请求 ID，处理作用域外的关联列为空 |

验证覆盖网关启动、文件输出和日志关联。完整的 AgentServer 联调、Linux 文件权限、macOS 和 AgentOS 部署尚待验证。

2026-12-22 复查 PR #1135 时，复现了直接写 YAML 的路径会忽略显式传入的 `harness` 更新。两条 YAML 写入路径现在使用同一份保存字段表，回归验证都能将 `harness` 从 `WARNING` 更新为 `DEBUG` 并回读。无效日志目录回退后，修正配置需在进程重新加载时生效。Windows 上的配置和日志定向回归共 47 项通过，5 项 Linux 权限测试跳过。

2026-12-22 使用锁定的 Runtime SDK `a359e1ea` 在 Windows 验证拆分。网关启动入口写出 `logs/gateway/runtime.log`，定向回归 42 项通过。目录用例覆盖独立目录、Runtime 根目录覆盖和回退。

2026-12-22 初版时间戳归档（带序号）在 Windows 本地源码环境验证，39 项通过，5 项 Linux 权限用例跳过。

归档名改为精确到秒后，在相同环境重跑 `test_log_rotation.py`、`test_logging_directory.py`、`test_logging_permissions.py` 和 `test_log_levels.py`，25 项通过，5 项 Linux 权限用例跳过。验证包含两份配置按键合并、独立组件实际轮转、同名归档受保护及保留规则。

2026-12-24 修复 `context_usage.jsonl` 在 Windows 文本模式下少算 CRLF 中 1 个字节的问题。使用多字节用量记录复验。文件正好达到 10 MiB 时继续保留，追加预计超出 1 字节时归档，保留最近 3 份编号归档。网关日志及 Web 用量定向回归 47 项通过。

- [中文日志参考](../../../docs/zh/reference/logging.md)
- [English logging reference](../../../docs/en/reference/logging.md)
