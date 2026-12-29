---
id: D-20261228-1631-agentos-northbound-tls
type: D
title: AgentOS 证书模式下 Gateway 北向明文监听退场方案
slug: agentos-northbound-tls
status: in-development
stage: active
approved-date: 2026-12-28
author: gcw_3GcDk5mt
author_email: zhuyutong8@huawei.com
reviewers: []
created: 2026-12-28
updated: 2026-12-28
domain: security
modules: [agentos, application, channel_manager, transport]
tags: [agentos, tls, web-proxy, nginx, fix]
scope: Gateway 按配置单监听，一体机证书部署下发回环地址供 Nginx 回源，保留无证书部署
related: [D-20261210-1341-agentos-auth-revocation]
files: []
---

# AgentOS 证书模式下 Gateway 北向明文监听退场方案

2026-12-28，需求方确认按 [#517](https://gitcode.com/openJiuwen/agent-gateway/issues/517) 收回 WebChannel 和第三方动态端口的直连入口。保留原无证书部署。平台入口配置和页面跳转由相应组件配套完成。

## 监听与兼容边界

- 只移除旧兼容改动中增加的第二个 socket 和地址参数。复用现有就绪、停止和重试机制，保留 19000 的客户端证书策略与动态端口的单向 TLS。TUI、南向转发、注册和会话吊销逻辑不变。
- 2026-12-28 复核确认，Gateway 按配置监听。WebChannel 使用 `--host` 或 `WEB_HOST`，动态端口使用 `channels.web_proxy.listen_host`。TLS 只决定传输方式和证书校验。地址选择与旧版页面 URL 生成相互独立。
- 一体机部署脚本在启用证书时将两处地址设为 `127.0.0.1`，由 Nginx 对外提供 HTTPS/WSS。共享 `.env` 保留无证书时的地址，不能覆盖服务注入的监听配置。

## 验收与切换

验证历史配置残留、端口冲突与回收、TLS 握手、明文拒绝、无证书恢复及非 AgentOS 部署。升级前确认第三方页面跳转和两类 Nginx 回源均就绪。Gateway 与部署脚本需配套升级和回退，避免老版本重新读取历史绑定地址。
