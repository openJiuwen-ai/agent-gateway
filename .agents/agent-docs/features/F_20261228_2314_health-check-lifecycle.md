---
id: F_20261228_2314_health-check-lifecycle
title: 探活服务统一管理启停和热更新
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/health_check]
files:
  - agent_gateway/health_check/health_check.py
  - tests/unit_tests/gateway/test_health_check_service.py
designs: []
design_note: 在单个服务实例内落实已有启停和配置重启约定，不改 Web API、配置格式和探活协议。
---

# 探活服务统一管理启停和热更新

2026-12-28，Refs #121。此前未找到维护该实例生命周期的专项记录。
依据 `IHealthCheck.stop()` 和 `docs/zh/reference/gateway-web-api.md` 第 8.4 节，
运行时更新要重启探活，停止后不能继续发送请求。故障证据见
[热更新与启停交错](../bugfix/health_check/B_20261228_2314_health-check-lifecycle.md)。

## 实施与取舍

应用装配负责启停，Web 的 `health_check.set_conf` 和 `heartbeat.set_conf` 共享同一实例。
在 `GatewayHealthCheckService` 内串行化启停和整次热更新，锁内复用任务创建、取消及回收逻辑。
仅给 Web 写操作加锁保护不了装配侧的 `stop()`；分别锁住两次调用也会暴露中间的停止状态。
锁不进入每次探活请求、消息转发或配置文件写回。

空更新直接返回，间隔校验和转换在停旧任务之前完成。旧任务退出后再写入配置、清空结果并按原运行状态重启。
等待旧任务时区分任务本身的取消和调用方取消；后者中断热更新时恢复原配置下的循环并向上传播取消。
不改变外部配置对象、活动时段或回传事件的格式。

## 验证与限制

在 Windows、Python 3.14 和仓库虚拟环境中，对 `0165fd471` 加本次改动执行：

```text
python -m pytest --no-cov -q -o log_cli=false --tb=short --show-capture=no -rs tests/unit_tests/gateway/test_health_check_service.py tests/unit_tests/gateway/test_heartbeat_contracts.py tests/unit_tests/gateway/test_app_web_handlers.py tests/unit_tests/gateway/test_application_assembly_contract.py tests/unit_tests/extensions/test_adx_control_files.py
```

586 项通过。ADX 文件系统用例需 `sh`，默认 PATH 下基线同样找不到该程序，测试进程加入 Git 的 `bin` 后通过。
`check_no_jiuwenswarm_import.py --include-tests` 对照既有基线新增 0 处。
未接真实 AgentServer 或外部渠道；若改动取消处理、Web 写回前的等待点或任务创建方式，需复测并发时序。
