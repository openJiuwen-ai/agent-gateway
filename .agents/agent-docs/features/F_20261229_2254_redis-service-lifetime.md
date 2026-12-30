---
id: F_20261229_2254_redis-service-lifetime
title: 企业服务图接管 Redis 运行时的回滚与停止
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [application, extensions/redis]
files: [agent_gateway/application/services.py, agent_gateway/extensions/redis/redis_runtime.py, tests/unit_tests/gateway/test_application_assembly_contract.py]
designs: [D-20261229-2247-redis-service-lifetime]
---

# 企业服务图接管 Redis 运行时的回滚与停止

2026-12-29，Refs #121。落实 `D-20261229-2247-redis-service-lifetime` 方案 A。
见[生命周期规约](../specs/application/S_01_redis-service-lifetime.md)与[故障记录](../bugfix/application/B_20261229_2254_redis-service-lifetime.md)。

## 决策与边界

运行时在客户端和健康任务均就绪时一起发布，失败或取消时负责未交接的客户端。
`_redis_client` 的身份决定健康任务能否继续写入；去掉和引用同步变化的启用标志及全局停止事件，
保留独立健康降级状态。关停先摘除再等待，不再向消费者提供关闭中的客户端。

企业装配立即登记绑定该实例的异步回调，装配失败时排在存储之后，成功后由 `GatewayServices.stop`
的 `finally` 调用。仅按版本或存储存在性判断会误关替代实例或漏掉尚未取得存储的路径。
正常停止顺序不变；前序停止抛错时只保证尝试关闭本项资源，不扩展为其他组件的全量回滚。
未更改存储选择、Cron 迁移、健康判定阈值、可选插件接口或逐帧转发逻辑。无设计方向偏差。

## 验证

Windows、Python 3.14.0、agent-core `386ec4188`、redis-py 8.0.0。基线 `306231b8a` 与其上本次差异。
使用 `python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no`：

- V1 至 V5：`tests/unit_tests/gateway/test_application_assembly_contract.py` 新增 14 项。
  基线加 `-c pytest.ini --rootdir=. --import-mode=importlib` 收集候选用例，确认两个生产模块加载自基线，
  8 败 6 过；候选 14 过。覆盖打开失败、探活取消、门控、缺依赖、重试耗尽、健康降级与恢复、
  迟到探活、存储及后续装配失败、无存储、正常停止、替换实例、前序停止和关闭同时失败。
- `tests/unit_tests/gateway/` 下的 `test_application_assembly_contract.py`、`test_gateway_shutdown_contract.py`、
  `test_runtime_client_assembly.py`、`test_startup_lifecycle.py`、`test_deployment_profile.py`、
  `test_session_map_repository_wiring.py`、`test_ag_ui_assembly.py`、`test_cron_live_bus.py`、
  `test_redis_keys.py`、全部 `test_config_poll*.py`，加 `tests/unit_tests/storage/` 和
  `tests/integration/gateway/test_listener_tls.py`，共 347 通过。
- V3、V4 的客户端与回环连接证据见故障记录。未跑全仓、真实 Redis 或外部企业集群。
  更换运行时、装配顺序、插件生命周期或健康任务调度后需复验。
