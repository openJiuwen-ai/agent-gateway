---
id: S_03_static-client
title: 固定目标 WebSocket 客户端规约
type: S
author: zhuyutong
author_email: zhuyutong8@huawei.com
modules: [southbound/orchestration, southbound/orchestration/static]
files: [agent_gateway/southbound/orchestration/assembly.py, agent_gateway/southbound/orchestration/static/client.py]
---

# 固定目标 WebSocket 客户端规约

## 选择与装配

- `resolve_agent_server_client` 保留模式校验和扩展优先级。显式 Runtime 缺少合法扩展时启动失败。内置 WebSocket 工厂仅在选择固定目标时执行，两个版本都使用 `StaticAgentClient`。
- 固定客户端按启动时的 `DeploymentProfile` 选择共享目录、进程恢复和预处理。个人版共享目录，有回调时可恢复本地进程，不查企业绑定。企业版不共享目录，不安装本地重启回调。
- 两个版本保留首连、TLS、心跳、就绪状态、按需重连、服务端推送和取消清理。扩展返回的客户端保留原对象和声明的能力，旧兼容类仍按原有规则处理远程目录。

## 发送

- 每条普通单次或流式请求经过一次 `gateway.southbound_dispatch`。扩展直接接管或拒绝时，默认路径不查包、不发包。
- 执行默认发送时，`StaticAgentClient._resolved_target` 在路由选定后、调用传输前对最终信封执行一次可选预处理。流式响应分片不重复预处理。预处理失败不得作为传输异常重发。
- 企业版以 `channel_context.routing` 中的机器人身份查询绑定，覆盖来报中的专家包，空绑定写入空列表。连接复用不缓存上次结果。业务扩展改写的普通参数不能取代路由身份。

覆盖入口见[实施记录](../../features/F_20261224_1000_enterprise-static-websocket.md)。
