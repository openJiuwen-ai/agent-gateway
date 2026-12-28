---
id: B_20261228_1651_agentos_web_tls
title: AgentOS Web TLS 仍对外提供明文入口
type: B
author: gcw_3GcDk5mt
author_email: zhuyutong8@huawei.com
modules: [channel_manager, transport, application]
files: [agent_gateway/application/single.py, agent_gateway/application/web.py, agent_gateway/dotenv_early.py, agent_gateway/channel_manager/web/web_connect.py, agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py, agent_gateway/transport/uvicorn_listener.py]
designs: [D-20261228-1631-agentos-northbound-tls]
---

# AgentOS Web TLS 仍对外提供明文入口

[缺陷 #517](https://gitcode.com/openJiuwen/agent-gateway/issues/517) 涉及 [旧兼容策略](../../features/F_20261218_2012_web_plaintext_compat.md) 的两处行为。部署传入节点地址时，监听器额外创建无 TLS 的 socket。仅取消变量又会失去服务地址保护和动态端口的回环限制。

移除额外监听路径。回环地址由部署脚本下发，Gateway 只保留服务环境对历史 dotenv 的优先级和既有证书校验。保留后续增加的监听生命周期和账户吊销逻辑。当前边界见 [Web TLS 规约](../../specs/agentos/S_03_web_tls_listeners.md)。

在 `bedd325e4` 上应用修复后，macOS、Python 3.11 的监听、TLS、装配和代理定向测试通过 321 项，Gateway 进程测试通过 4 项。服务下发回环地址时仅在回环监听，TLS 模式拒绝明文，显式清空 TLS 配置后恢复 WS，19001 行为不变。升级和回退必须配套更新部署脚本并重新渲染。实际平台页面跳转仍需联调。
