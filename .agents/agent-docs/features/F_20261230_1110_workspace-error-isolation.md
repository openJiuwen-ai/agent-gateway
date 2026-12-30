---
id: F_20261230_1110_workspace-error-isolation
title: Web 工作区异常匹配复用本地能力探测
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/web_method_register/workspace.py
  - tests/unit_tests/enterprise/workspace/test_workspace_web_handlers.py
designs: []
design_note: 限定既有个人版宿主探测的使用范围，不改变本地或转发路径选择、请求格式与错误契约。
---

# Web 工作区异常匹配复用本地能力探测

Refs #121。`app_web_handlers._register_web_handlers` 注册工作区 RPC，企业版转发，
个人版按宿主能力选择本地或转发。此前仅缓存布尔结果，异常匹配又独立加载宿主。
本次在原探测点保存可捕获的异常类型元组，未探测为 `None`，无宿主为空元组。
企业版始终匹配空元组。正常请求不增加导入或 I/O，失败和取消不再探测或临时造异常类。
本地服务创建、删除后重测用量、大文件令牌及 `workspace.usage` 不变。

没有通过统一改成远程调用消除[既有反向依赖](../../rules/dependency-boundaries.md)：
个人版本地文件服务可在 Agent 不可用时执行，不能据此假设远程能力与本地等价。
保留原有进程级探测生命周期，不支持运行中替换宿主包。

## 验证

2026-12-30，Windows / Python 3.14.0，`2d97748fe` 加本项差异。`python -m pytest --no-cov -q -o log_cli=false`
运行 `tests/unit_tests/` 下 `enterprise/workspace`、`enterprise/test_workspace_quota_usage.py`、
`gateway/test_app_web_handlers.py`、`gateway/test_e2a_proxy{,_reconnect,_trace}.py`、
`test_web_http.py`、`gateway/test_web_http_edition_mount.py`，746 项通过。
导入计数、负向对照与取消见[故障记录](../bugfix/channel_manager/web/B_20261230_1110_workspace-error-isolation.md)。
含测试的依赖守卫对照干净主仓快照无新增。未跑全仓或真实宿主、AgentServer 联调。
宿主装配或异常协议变化时应重验本地错误详情、企业转发与取消。
