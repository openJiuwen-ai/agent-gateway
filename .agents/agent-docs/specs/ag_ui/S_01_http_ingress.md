---
id: S_01_http_ingress
title: AG-UI HTTP 入口规约
type: S
author: Yukuan Jia
author_email: jiayukuan@huawei.com
modules: [agent_gateway/channel_manager/protocol/ag_ui]
files: [agent_gateway/channel_manager/protocol/ag_ui/http.py, agent_gateway/channel_manager/protocol/ag_ui/identity.py, agent_gateway/channel_manager/protocol/ag_ui/backend.py, agent_gateway/channel_manager/protocol/ag_ui/store.py, agent_gateway/channel_manager/protocol/ag_ui/db_store.py, agent_gateway/storage_assembly/ag_ui.py, agent_gateway/channel_manager/web/web_channel_app.py, agent_gateway/channel_manager/web/web_connect.py]
---

# AG-UI HTTP 入口规约

个人版和企业版的 WebChannel 均默认注册 `POST /api/ag-ui/run` 及其 `OPTIONS` 预检入口。请求体和事件格式见 [AG-UI 接入指南](../../../../docs/zh/AG-UI.md)。

- Origin 校验默认关闭。运行响应和通过的预检返回 `Access-Control-Allow-Origin: *`。
- 设置 `AGENT_GATEWAY_ENABLE_ORIGIN_CHECK=1` 后，`OPTIONS` 和 `POST` 复用 WebSocket 的 `AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS` hostname 匹配规则。`none` 允许缺少 Origin 头的请求。`Origin: null` 和未获准的来源返回 HTTP 403 和 `ORIGIN_NOT_ALLOWED`。Origin 拒绝发生在认证和会话创建之前。
- 开启校验时，通过来源校验的运行响应和成功预检返回 `Vary: Origin`，并在请求带 Origin 时以该值返回 `Access-Control-Allow-Origin`。
- 预检接受 `POST`，允许 `Content-Type`、`Authorization` 和 `Accept` 请求头。企业用户面额外允许 `X-Group-Id`、`X-Bot-Id` 和 `X-User-Id`。其他预检方法或请求头返回 HTTP 403 和 `CORS_NOT_ALLOWED`。
- `POST` 保留 WebChannel 握手认证。仅在用户面关闭且未配置握手认证时允许匿名身份。握手拒绝返回 HTTP 401，握手用户与平台用户冲突返回 403。
- [企业用户面](../enterprise/S_01_user_plane_auth.md)每轮复核平台会话及作用域，在 claim 和业务扩展之前检查实例准入和 Agent 写权限。按组织、Agent、用户的有序版本化编码隔离线程。凭据和组织列表不进入线程，业务上下文只携带用户、组织、机器人及来源。
- 以真实用户和同一可信 routing、user_groups 投影构造创建、历史、消息、会话模型查询及取消信封。保留下游逐操作授权，只有明确派发前拒绝才按未受理处理。已经受理或结果未知的执行不能按授权错误直接释放。
- Gateway 忽略宿主 `event_type=keepalive` 控制帧。业务事件须在同一执行的 `execution.status` 确认为 `accepted` 后到达，否则流以 `RUN_ERROR` 和 `HOST_PROTOCOL_ERROR` 结束。

## 线程执行权与终态

- WebChannel 在监听前根据版本、部署形态和 Gateway 数据库配置自动选库并检查存储，将就绪实例保存在 `app.state.ag_ui_store`。个人版沿用既有文件与表结构，企业单机跟随 Gateway 数据库。企业分布式、主备和多副本必须共享存储，Redis 降级或缩到单副本不改变部署声明。嵌入调用方仍可直接注入异步实现或原同步 SQLite 实例。切换流程见接入指南。
- 以服务端确认的 principal 和 threadId 隔离线程。一次 claim 同时登记 runId 和唯一 request_id，按占用、历史不完整、重复运行的顺序报告冲突。只有当前 request_id 可以保存或释放，拒绝过期执行者的操作。
- 数据库占用超时或取消后，在独立的限时范围内联查线程和运行记录。仅在原始键、运行、请求、当前占用和快照全部一致时按令牌释放，保留运行登记。无法核实时禁止自动解锁或派发。
- 派发前复核 Agent 权限被取消、首次 Runtime 选路失败或被取消时，核对本次请求标识。确认未派发或受理前明确拒绝时保留待办，先释放再报告 RUN_ERROR。首次宿主调用之后的重选路失败不属于此类。
- 校验失败保留原待办与已登记的 runId。宿主确认 accepted 后才消费原待办。对执行结果不明的请求执行定向取消，未确认停止时保留占用，确认停止但历史不完整时保留 blocked。
- 普通完成、等待客户端工具及扩展短路均先原子保存并释放，再发送 RUN_FINISHED。终态提交后禁止再次清理、撤销宿主或覆盖后继请求。丢失提交回执时，仅在回读能证实本次写入后报告成功。
- 存储故障在开流前返回 HTTP 503 STORE_UNAVAILABLE，开流后尽力发 RUN_ERROR。不得切换到本地库或自动重放下游调用。对取消中的写事务等待结果，避免后台线程写入与清理交错。

## 生产部署

Origin 校验关闭且未配置认证时，能访问 Gateway 的网页可跨站以匿名身份调用 Agent 并读取 SSE 响应。生产环境应配置认证，并可按需启用共享 Origin 校验或使用前置反向代理限制浏览器来源。对公网或不受信任的网络开放时，应要求调用方提供有效凭据。
