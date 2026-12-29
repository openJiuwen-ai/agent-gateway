---
id: F_20261228_2028_web-cron-request-checks
title: 统一 Web 定时任务的控制器和任务 ID 检查
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: Web 注册函数内部的单模块重构，沿用现有请求和响应契约。
---

# 统一 Web 定时任务的控制器和任务 ID 检查

2026-12-28，Refs #121。此项只维护 Web 请求的前置检查，不替代任务归属或调度器的规则。

## 实施与决策

HTTP 映射和 WebSocket 都使用 `_register_web_handlers` 注册的 `cron.job.*`。
原先九个入口各自决定控制器缺失时的响应，其中六个还分别校验对象与 ID。
现在 `_require_cron_controller` 在请求时解析可能延迟装配的引用，缺失时只发一次 `INTERNAL_ERROR`。
`_require_cron_job_id` 再检查参数对象和非空 ID，失败返回 `BAD_REQUEST`，成功交还同一次解析的控制器和去空白后的 ID。
无效 ID 不再读取 `patch`、`enabled` 或 `count`，这些字段的有效性仍由各操作判断。

没有给所有入口套统一的参数校验：`list`、`meta`、`create` 不要求 ID，项目删除有自己的错误码。
未缓存控制器，也没有把归属查询放到操作字段校验之前。`CronOwnershipChecker`、租户回填和控制器调用保留原位置。
每次请求多一次或两次本地协程调用，成功路径不新增调度等待、查询或南向请求，不涉及逐帧处理。

## 验证与限制

Windows、Python 3.14.0，使用仓库虚拟环境，agent-core `4b98e748`、agent-protocol `3d70ab8a`，基线 `c7d7af183`。
在原实现上先运行新增的 15 项注册入口测试，全部通过；覆盖控制器缺失优先、延迟装配、
非法请求不查任务，以及有效 ID 和连接身份传给归属检查后未命中的响应。

候选执行 `python -m pytest --no-cov -q -o log_cli=false tests/unit_tests/gateway/test_app_web_handlers.py tests/unit_tests/gateway/test_cron_tenant_backfill.py tests/unit_tests/gateway/test_startup_review_regressions.py tests/unit_tests/test_web_http.py`，609 项通过。
`scripts/check_no_jiuwenswarm_import.py --include-tests` 对照同版本干净基线，原有 6 处命中，新增 0 处。
未连真实 AgentServer 或企业集群，未测延迟。注册、控制器引用或 HTTP 映射变更时应重跑上述测试。
