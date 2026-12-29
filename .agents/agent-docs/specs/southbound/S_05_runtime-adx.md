---
id: S_05_runtime-adx
title: Runtime 原生 ADX 数据面
type: S
author: neatline
author_email: fuyipeng3@huawei.com
modules: [southbound, extensions/runtime_management_extension]
files: [agent_gateway/extensions/runtime_management_extension/adx.py, agent_gateway/southbound/control/runtime.py, agent_gateway/southbound/data/http_sse.py, agent_gateway/southbound/orchestration/delegated/client.py, agent_gateway/extensions/runtime_management_extension/runtime_routed_client.py]
---

# Runtime 原生 ADX 数据面

- 默认关闭。开启后只接受与可信 HTTPS 来源、Environment ID 和单个业务端口完全匹配的标准 SSE 地址。不得接收路由下发的密钥、查询、片段、用户信息或链路 mTLS 绑定。
- 探活、普通与流式请求、推送和每次重连均保留实例及端口前缀。发送前校验路径和冲突头，使用本地 X-Auth，不跟随重定向。管理面和无路由请求不得使用此密钥。
- 推送池以完整实例基址隔离。中断只发给会话活动流目标和当前路由。原模式保持原有广播策略。
- 只有 RuntimeRoutedAgentClient 装配时读取环境配置。静态 HTTP 和一体机 adx_router 不使用此策略。服务凭据 X-Agent-RPC-Token 仍由本地配置生成，忽略调用者传入的同名头。
- 显式管理广播以完整实例地址去重，排除无路由默认地址。反向 RPC 回包使用现有 RpcOriginTable 的一次性来源记录。
