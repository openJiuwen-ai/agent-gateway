---
id: F_20261222_1312_heartbeat-job-request
title: Heartbeat 代理统一按任务 ID 组装请求
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/heartbeat]
files:
  - agent_gateway/heartbeat/proxy.py
  - tests/unit_tests/gateway/test_heartbeat_contracts.py
designs: []
design_note: 单模块内部去重，保留现有代理接口、请求字段和异常语义。
---

# Heartbeat 代理统一按任务 ID 组装请求

2026-12-22，Refs #121。按 [Web API 参考 8.2](../../../docs/zh/reference/gateway-web-api.md)，
任务访问依赖当前会话和用户。`get`、`update`、`delete`、`toggle`、`preview`、`run_now`、
`cancel` 原先各自组装访问上下文。现在 `_request_job` 统一传递 `job_id`、固定渠道 `web`、
访问会话和用户，只有操作参数进入任务数据。各方法仍自行决定提取 `job` 还是返回完整结果。

`list`、`create` 有不同的渠道或会话来源，`meta` 不需要任务 ID，因此保留各自的请求路径，
不让通用 `_request` 按操作名分支。未改变 Web、TUI 的校验或 AgentServer 的任务归属判断。

## 验证

- Windows、Python 3.14，使用仓库 `.venv`，通过 `PYTHONPATH` 加载锁定的 agent-core
  `c08d6f8a5` 和 agent-protocol `3d70ab8a9` 源码。独立环境的 `uv sync --locked --extra test`
  长时间无进展后停止，未验证完整锁定环境。
- 对 `tests/unit_tests/gateway/` 下的 `test_heartbeat_contracts.py`、`test_app_web_handlers.py`、
  `test_cli_channel_handlers.py` 运行 `python -m pytest --no-cov`。加 `-k heartbeat` 时，
  `develop` 基线 `4aabbc19c` 加新增用例及重构后均为 21 项通过；重构后三个文件共 367 项通过。
- 用模拟客户端对照基线和候选：11 种操作参数组合、3 种会话及用户输入、10 种成功或失败响应，
  共 330 组。每次只发送一个请求，方法、渠道、会话、用户、流式标志、参数及返回值或异常一致。
- 另用 `st_test` 的 `start_gateway`、`GatewayWsClient` 和 `StubAgentServer` 做本地黑盒验证。
  经 `/ws` 调用上述七种操作，每次均收到预期响应，替身各收到一条非流式 `heartbeat.job`
  请求，渠道和操作参数符合预期。查询缺少 ID 时返回 `BAD_REQUEST` 且不转发，空结果返回 `NOT_FOUND`。
  未连接真实 AgentServer；代理或 E2A 归一化逻辑变化后需重验。
