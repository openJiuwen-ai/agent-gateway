---
id: S_05_web-proxy-release-binding
title: Web 代理实例引用的归还规约
type: S
author: mingo007
author_email: maoqiming1@huawei.com
modules: [channel_manager]
files:
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_connect.py
  - agent_gateway/channel_manager/protocol/web_proxy/web_proxy_listen.py
---

# Web 代理实例引用的归还规约

适用于 HTTP、事件流、WebSocket 隧道和 `3rdagent.web` 控制请求。端口不持有实例引用。
本规约只约束代理与解析器的交接，不改变[账户吊销规约 4.2e](../agentos/S_02_auth_revocation_subscription.md)
中的实时复核、登记与摘除要求。

1. 在同一事件循环内，请求在调用解析器前同步取得解析器及对应的兼容释放回调。
   挂载方可以停用或替换二者。旧请求退出时不得从通道重新选择回调，后续请求按新配置解析。
2. 解析异常或未返回有效端点时，代理不负责释放。返回非空端点和专属回调时只调用该零参数回调。
   返回地址或 `(地址, None)` 时，仅用当时的兼容回调，传入解析时的业务用户和 Agent 类型，
   不传 IAM UUID。没有对应回调时不调用其他扩展。
3. 普通转发、隧道和控制请求在退出时归还，包含已取得端点后的错误或取消。
   事件流交给 ASGI 后，由流在退出时关闭上游并归还，包括首字节前取消；创建响应时不提前归还。
   每次取得的引用至多发起一次归还，回调的普通异常记录日志，不重试或改用另一回调。

兼容接口按业务键归还，不保证同一扩展内部重建实例后的代次隔离。需要此保证的扩展应返回
实例专属回调。代理不保证第三方回调自身失败或再次被取消后的清理结果。

2026-12-31：[实施及验证](../../features/F_20261231_0525_web-proxy-release-binding.md)、
[重配期间的引用错误](../../bugfix/channel_manager/B_20261231_0525_web-proxy-release-binding.md)。
