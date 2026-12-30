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

## 动态监听的释放

最近一次修订日期：2026-12-31。[实施依据](../../features/F_20261231_0452_web-proxy-stop-drain.md)。

- `WebPortManager.reconcile` 从当前表移除监听后，不再接收该绑定的新请求。同一管理器的后续绑定
  必须等待本批 `stop` 结束。注册表移除端口不关闭共享会话。
- `close_all` 摘除资源后先停重试任务，再等待全部监听的停止操作，最后尝试关闭仍属本挂载的两种客户端会话。
  仅清除仍指向已成功关闭对象的引用。其他关闭操作失败不豁免后续清理。
- 摘除后，调用方取消不打断上述工作。收齐本批结果后优先传播取消，否则传播按批次和输入顺序的首个错误。
  等锁时取消不提交本次操作。底层停止时限不变，不保证发生关闭错误的地址已经释放。

回归入口：`tests/unit_tests/channel/test_web_proxy_stop.py`、`tests/integration/gateway/test_listener_tls.py`。
