---
id: F_20261207_1141_ag_ui_default_access
title: AG-UI 默认启用与开放跨域访问
type: F
author: Yukuan Jia
author_email: jiayukuan@huawei.com
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files: [agent_gateway/channel_manager/protocol/ag_ui/http.py, tests/unit_tests/gateway/test_ag_ui.py, tests/unit_tests/gateway/test_web_http_edition_mount.py, examples/ag-ui-rps/app.mjs, examples/ag-ui-rps/index.html]
designs: []
design_note: 本次是现有 AG-UI 入口默认行为的小范围修正，没有独立设计文档。
---

# AG-UI 默认启用与开放跨域访问

## 背景

AG-UI 路由已经随 WebChannel 装配，但此前需要设置专用环境变量并维护 Origin 白名单。浏览器示例因此需要额外启动配置。

## 决策

- `POST /api/ag-ui/run` 和预检路由默认随 WebChannel 注册，不再读取 `AG_UI_ENABLED`。
- AG-UI 移除 `AG_UI_ALLOWED_ORIGINS`，客户端可从任意 Origin 连接现有端口。范围和预检规则见 [AG-UI HTTP 入口规约](../specs/ag_ui/S_01_http_ingress.md)。
- 跨域响应使用通配符。浏览器可显式传递 `Authorization` 请求头，WebChannel 握手认证决定请求身份。

## 验证

- 本地工作区相对 `HEAD` 的候选改动通过 83 项 AG-UI 和 WebChannel 挂载测试，覆盖跨域 SSE、认证失败、预检及两个版本的挂载。命令为 `.venv/bin/python -m pytest --no-cov -q tests/unit_tests/gateway/test_ag_ui.py tests/unit_tests/gateway/test_web_http_edition_mount.py`。
- `node --test examples/ag-ui-rps/game.test.mjs` 通过 7 项示例测试，使用模拟 SSE。
- 通道生命周期套件中的 `test_dingtalk_sdk_start_failure_marks_runtime_failed` 在候选和基线均因状态为 `RUNNING` 而失败。真实浏览器及 AgentServer 联调未执行。

## 检视修订

AG-UI 的 `OPTIONS` 和 `POST` 复用 WebChannel 的 Origin 开关和 hostname 列表，避免部署方启用来源校验时只收紧 WebSocket。默认仍返回通配 CORS。例子的失败提示改为检查端口、认证和宿主能力。当前入口契约见 [AG-UI HTTP 入口规约](../specs/ag_ui/S_01_http_ingress.md)。

相对 `b8f3e2ec3` 的工作区改动覆盖允许和拒绝的 Origin、`Origin: null`、无 Origin 请求及拒绝时无宿主调用。AG-UI、版本挂载、WebChannel 双协议和轨迹 HTTP 共 141 项测试在复跑中通过，RPS 示例 7 项通过。首次运行出现一次 WebSocket ping 无响应，复跑及基线对照均通过。
