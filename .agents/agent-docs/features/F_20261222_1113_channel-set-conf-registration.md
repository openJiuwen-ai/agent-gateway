---
id: F_20261222_1113_channel-set-conf-registration
title: Web 按渠道类型绑定配置写入方法
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 仅调整既有 Web 配置写入处理器的绑定方式，RPC 契约不变。
---

# Web 按渠道类型绑定配置写入方法

2026-12-22，Refs #121、!1147。Telegram、WhatsApp、Discord、Slack、WeCom 和微信的
`set_conf` 共用一个异步处理器。按检视意见取消循环注册，在各自的 `get_conf` 之后显式注册
`set_conf`，方便按完整 RPC 名查找并核对读写配对。注册时仍用 `partial` 绑定 `ChannelType`
成员，处理器使用枚举值作为配置键。飞书、小艺和钉钉仍走各自的专用流程。

微信数值校验先于配置更新。写回或清缓存失败时保留原告警（Slack 为英文），继续调度配置同步。
对外契约见 [Web API 参考](../../../docs/zh/reference/gateway-web-api.md)。

## 验证

- Windows、Python 3.14，按仓库锁定版本加载 agent-core 和 agent-protocol 源码。在 `tests/unit_tests/`
  下用 `python -m pytest --no-cov` 运行 `gateway/` 的 `test_app_web_handlers.py`、
  `test_web_req_method_routing.py`、`test_channel_sync.py` 和 `channel/test_web_channel_user_id.py`，
  检视修改前 342 项通过，修改后 349 项通过。新增六个渠道绑定用例和 Slack 写回失败用例。
- 对照 !1147 修改前的处理器，用模拟管理器和写回、清缓存、下发替身比对 672 种组合，
  响应、配置、调用参数和日志均一致。
- 另通过 `WebChannel.invoke_method_handler`、真实 `ChannelManager` 和临时 YAML 验证 19 次调用，
  覆盖六个渠道的成功写入、管理器缺失、参数类型错误和微信非法数值。未连接外部 IM 服务或 AgentServer。
- 改为逐条注册后，复跑上述 349 项测试全部通过，672 种组合与循环注册时结果一致。
  在真实 `WebChannel` 上核对六组读写方法相邻，枚举绑定、四参签名和 `local_only` 标记均符合预期。
- 同步 !1145 的共享 `get_conf` 后，上述四个测试文件共 366 项通过，672 种写入组合与重构前一致。
  用真实 `WebChannel` 和 `ChannelManager` 分别写入六个渠道的不同配置，再逐一读回，12 次调用均符合预期。
