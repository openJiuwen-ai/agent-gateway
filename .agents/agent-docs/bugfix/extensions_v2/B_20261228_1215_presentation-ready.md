---
id: B_20261228_1215_presentation-ready
title: 没有应用形态插件时页面就绪通知被误转发
type: B
author: "lizhiyuan"
author_email: "lizhiyuan65@huawei.com"
modules: [agent_gateway/extensions_v2]
files:
  - agent_gateway/extensions_v2/runtime.py
  - agent_gateway/extensions_v2/webui/bridge.py
  - tests/unit_tests/gateway/extensions_v2/test_gateway_browser_bridge.py
  - agent_gateway/extensions_v2/docs/specs/S_11_application-presentation.md
designs: []
design_note: 沿用 S_11 的槽位归属和 WebUI 既有回执，不新增协议。
---

# 没有应用形态插件时页面就绪通知被误转发

## 现象与影响

[Swarm #9074](https://gitcode.com/openJiuwen/jiuwenswarm/issues/9074) 中，页面打开后出现两次 `slot not allowed: application.presentation`。浏览器在连接就绪和能力声明更新后都可能发送就绪通知。

## 根因与修复

[S_11](../../../../agent_gateway/extensions_v2/docs/specs/S_11_application-presentation.md) 将该槽位交给 Gateway。没有处理器时，运行时直接放行了请求，AgentServer 按自身允许的槽位列表拒绝了它。

Gateway 启动后接收该应用槽位未指定包的 `ui.ready`，沿用现有策略校验、报文校验和插件分发。没有提供者时返回 `unhandled`。共享槽位继续交给后续处理方，AgentServer 的允许列表保持不变。

## 回归证据与限制

测试覆盖重复通知、注册提供者、策略拒绝、无效报文和共享槽位。通过 Swarm 的 WebSocket 连续发送两次通知，均收到正常的未处理回执。共享侧栏槽位返回 `no_contribution`，未知槽位仍返回 `SCHEMA_ERROR`。测试范围为 Web 连接与宿主请求处理，不含桌面小窗渲染。
