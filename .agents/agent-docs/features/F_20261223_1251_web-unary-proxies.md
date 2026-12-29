---
id: F_20261223_1251_web-unary-proxies
title: Web 纯透传方法共用单次请求代理注册
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 仅复用 Web 内部代理注册，方法、请求和响应契约不变。
---

# Web 纯透传方法共用单次请求代理注册

2026-12-23，Refs #121。依据 `docs/zh/reference/gateway-web-api.md` 的会话、项目和附件接口，
本次单独记录注册方式，不改变 AgentServer 的业务职责。

## 决策

原先 13 个处理器和文件代理分别拼接方法、日志标签和请求上下文。现在由同一注册函数绑定
`ReqMethod`，用其值作为注册名和标签，保留注册顺序、`user_id` 参数和请求时解析客户端的行为。
六个项目方法仍把非字典参数归一为空对象，其余方法仍交给 `proxy_unary_request` 处理。
不按方法前缀自动注册，也不合并带生命周期监听、预热、广播、上传预处理或自定义超时的入口，
以免漏掉副作用或改变失败响应。

## 验证

基线 `25f42ec81`，Windows / 仓库 `.venv` Python 3.14。已安装的旧 core 缺少 `extension.conflicts`，
基线注册失败；通过 `PYTHONPATH` 指向锁定源码 agent-core `c08d6f8a5`、agent-protocol `3d70ab8a`
的 `e2a-python-sdk` 后，原实现带新增测试运行 `-k "web_unary_proxy or session_management"` 45 项通过。
候选使用相同环境，`python -m pytest --no-cov -q -o log_cli=false`：

- `tests/unit_tests/` 下 `gateway/test_app_web_handlers.py`、`gateway/test_e2a_proxy*.py`、
  `test_web_http.py`、`channel/test_web_channel_ws_sessions.py` 共 556 项通过；核对迟绑定、参数边界、请求身份和失败响应。
- `st_test/testcases_gateway/` 下 `test_gateway_proxy_unary.py`、`test_gateway_agent_unavailable.py`、
  `test_gateway_forward_passthrough.py::test_proxy_params_passthrough` 共 6 项通过；本地 `/ws` 到 StubAgentServer
  验证会话列表、参数透传和断连。未运行全仓或真实 AgentServer；方法枚举、注册或分派签名变化时须复验。
