---
id: S_01_http_ingress
title: AG-UI HTTP 入口规约
type: S
author: Yukuan Jia
author_email: jiayukuan@huawei.com
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files: [agent_gateway/channel_manager/protocol/ag_ui/http.py, agent_gateway/channel_manager/web/web_channel_app.py]
---

# AG-UI HTTP 入口规约

个人版和企业版的 WebChannel 均默认注册 `POST /api/ag-ui/run` 及其 `OPTIONS` 预检入口。请求体和事件格式见 [AG-UI 接入指南](../../../../docs/zh/AG-UI.md)。

- Origin 校验默认关闭。运行响应和通过的预检返回 `Access-Control-Allow-Origin: *`。
- 设置 `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` 后，`OPTIONS` 和 `POST` 复用 WebSocket 的 `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS` hostname 匹配规则。`none` 允许缺少 Origin 头的请求。`Origin: null` 和未获准的来源返回 HTTP 403 和 `ORIGIN_NOT_ALLOWED`。Origin 拒绝发生在认证和会话创建之前。
- 开启校验时，通过来源校验的运行响应和成功预检返回 `Vary: Origin`，并在请求带 Origin 时以该值返回 `Access-Control-Allow-Origin`。
- 预检接受 `POST`，允许 `Content-Type`、`Authorization` 和 `Accept` 请求头。其他预检方法或请求头返回 HTTP 403 和 `CORS_NOT_ALLOWED`。
- `POST` 复用 WebChannel 握手认证。认证未配置时使用匿名身份。认证失败时返回 HTTP 401，且不创建宿主会话。
- Gateway 忽略宿主 `event_type=keepalive` 控制帧。业务事件须在同一执行的 `execution.status` 确认为 `accepted` 后到达，否则流以 `RUN_ERROR` 和 `HOST_PROTOCOL_ERROR` 结束。

## 生产部署

Origin 校验关闭且未配置认证时，能访问 Gateway 的网页可跨站以匿名身份调用 Agent 并读取 SSE 响应。生产环境应配置认证，并可按需启用共享 Origin 校验或使用前置反向代理限制浏览器来源。对公网或不受信任的网络开放时，应要求调用方提供有效凭据。
