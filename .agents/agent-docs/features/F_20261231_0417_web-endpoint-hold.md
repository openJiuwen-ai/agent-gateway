---
id: F_20261231_0417_web-endpoint-hold
title: 托管 Web 端点在交付前统一归还活动引用
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [southbound/orchestration/managed]
files: [agent_gateway/southbound/orchestration/managed/client.py, tests/unit_tests/extensions/test_agentos_router.py]
designs: []
design_note: 单个托管客户端内修正既有资源清理约定，不改公开签名和协议。
---

# 托管 Web 端点在交付前统一归还活动引用

2026-12-31，Refs #121。沿用[托管客户端的请求与资源边界](../specs/southbound/S_02_adx-managed-client.md#请求与资源边界)。
`ManagedAgentClient.resolve_web_endpoint` 在拿到实例后用同一个 `finally` 处理所有未返回有效 URL 的出口，
覆盖已有和首次创建实例。清理查平台状态时请求仍持有引用；清理异常或请求取消也能归还。
不在每个分支重复释放，也不把尚未交付的引用推给北向调用者。回调按取得的实例代次释放，
保留字符串返回方式和旧版配对释放入口。不改变后台清理、平台保留、就绪缓存或追踪策略。

## 验证与限制

以 `8b1b408d1` 为基线，在 Windows 上使用 `python -m pytest --no-cov -q -o log_cli=false`：

- Python 3.11.18 加载原生产模块运行新增 9 项，6 项失败、3 项通过，见[故障记录](../bugfix/southbound/B_20261231_0417_web-endpoint-hold.md)。
- Python 3.11.18、3.14.0 分别运行 `extensions` 下的 `test_agentos_router`、`test_agentos_agent_manager`、
  `test_adx_router`、`test_adx_router_recovery`、`test_adx_router_network`、`test_runtime_state_lifecycle`，
  以及 `gateway/test_web_proxy_router_startup`。基线各 401 通过，候选各 410 通过，含新增 9 项。
  两侧各有同样的 5 项工作区测试在创建符号链接时因 `WinError 1314` 失败，未跳过或修改断言。
- 反向依赖守卫无新增。使用真实管理器、扩展委托与 ADX 适配器，平台调用由测试后端提供，未接真实集群。

改变实例获取的计数规则、后台清理取消方式或 Web 端点返回形态时需重验。
