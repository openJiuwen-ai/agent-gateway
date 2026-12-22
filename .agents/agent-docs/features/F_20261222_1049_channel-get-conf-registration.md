---
id: F_20261222_1049_channel-get-conf-registration
title: Web 按渠道类型注册配置读取方法
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules: [agent_gateway/channel_manager/web]
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 仅收敛已有 Web 配置读取方法的注册逻辑，RPC 契约不变。
---

# Web 按渠道类型注册配置读取方法

2026-12-22，Refs #121、!1145。Telegram、WhatsApp、Discord、Slack、WeCom 和微信
共用直接读取 `ChannelManager` 配置的处理器。注册时只指定 `ChannelType` 成员，
用其值生成配置键和 RPC 方法名，日志复用方法名，避免手写两份通道名时配错。

不遍历整个枚举：飞书、小艺、钉钉已有专用逻辑，新增枚举成员也不应自动开放 RPC。
各通道的写入逻辑和注册顺序保持不变。对外行为沿用 [Web API 参考](../../../docs/zh/reference/gateway-web-api.md)。

## 验证

- Windows、Python 3.14、仓库指定的上游依赖。`python -m pytest tests/unit_tests/gateway/test_app_web_handlers.py --no-cov`
  在检视修改前后分别通过 291、297 项，均有一项 `path.set` 测试因 `pysbd` 的非法转义告警失败。
  临时用 `-W default::SyntaxWarning` 运行后，按原配置复跑 298 项全部通过，未修改仓库告警策略。
- 新增六个参数化用例，按公开方法名读取各自的配置。另用 `WebChannel.invoke_method_handler`
  配合模拟的管理器和响应出口，验证六个通道的正常读取、管理器缺失、读取异常及日志前缀，18 个场景通过。
  未连接外部 IM 服务。
