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

- 入口接受任意 Origin。运行响应和通过的预检返回 `Access-Control-Allow-Origin: *`。
- 预检接受 `POST`，允许 `Content-Type`、`Authorization` 和 `Accept` 请求头。其他预检方法或请求头返回 HTTP 403 和 `CORS_NOT_ALLOWED`。
- `POST` 复用 WebChannel 握手认证。认证未配置时使用匿名身份。认证失败时返回 HTTP 401，且不创建宿主会话。

## 生产部署

生产环境应配置认证，或通过前置反向代理限制浏览器 Origin。Origin 限制仅约束浏览器跨域访问。对公网或不受信任的网络开放时，应要求调用方提供有效凭据。
