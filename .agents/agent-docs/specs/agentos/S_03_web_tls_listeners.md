---
id: S_03_web_tls_listeners
title: AgentOS Web TLS 监听规约
type: S
author: gcw_3GcDk5mt
author_email: zhuyutong8@huawei.com
modules: [agentos, channel_manager]
files: [agent_gateway/application/web.py, agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py]
---

# AgentOS Web TLS 监听规约

- 主端口使用 `--host` 或 `WEB_HOST`，每个已注册的 `web_svc_port` 使用 `channels.web_proxy.listen_host`。Gateway 不根据 TLS 或运行模式改写监听地址。通告地址独立于监听地址。
- 一体机启用证书时，部署脚本将两处监听地址设置为 `127.0.0.1`，外部通过 Nginx 访问。服务注入的运行模式、Web 地址、端口和 TLS 变量优先于共享 dotenv 文件，包括显式空值。
- 主入口沿用客户端证书策略，动态端口由启动流程装配单向 TLS 上下文。企业强制链路模式的协议限制仍有效。无证书部署仍按配置提供 HTTP/WS。任何模式下均不再根据旧明文地址额外监听。
