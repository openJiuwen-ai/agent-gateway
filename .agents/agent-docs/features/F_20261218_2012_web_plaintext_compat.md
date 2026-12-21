---
id: F_20261218_2012_web_plaintext_compat
title: WebChannel 在同一端口兼容旧客户端
type: F
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules:
  - agent_gateway/application
  - agent_gateway/channel_manager/web
  - agent_gateway/transport
files:
  - agent_gateway/application/single.py
  - agent_gateway/application/web.py
  - agent_gateway/channel_manager/web/web_connect.py
  - agent_gateway/transport/uvicorn_listener.py
  - agent_gateway/dotenv_early.py
designs: []
design_note: "沿用 #276 的 TLS 配置，移植 release/0.1.1 的双监听实现。"
---

# WebChannel 在同一端口兼容旧客户端

一体机的 Nginx 通过回环地址访问 HTTPS/WSS。存量客户端只会连接节点 IP
上的 HTTP/WS，因此兼容期使用两个具体 IP 共享 `WEB_PORT`。两个监听器复用同一
应用和业务鉴权，只有主入口校验 TLS。额外入口覆盖全部 WebChannel 路由，
部署时应限制源地址。迁移完成后将 `AGENT_GATEWAY_WEB_PLAINTEXT_HOST` 设为 `off`。

单个 Uvicorn 服务持有两个监听套接字，避免重复执行应用启动和退出逻辑。
任一地址绑定失败时整个服务都不就绪。AgentOS 保留部署注入的监听地址，
共享配置中的历史 `WEB_HOST` 仍可用于无证书回退。

develop 的企业版强制链路 mTLS 将监听切换为仅 HTTP 的受保护服务，
此时配置额外明文地址会拒绝启动。监听集成测试覆盖协议隔离、握手鉴权、
绑定冲突与资源释放。进程测试验证单监听、双监听和证书配置错误。
部署依赖配套的 AgentOS 服务环境，未验证多机漂移。
