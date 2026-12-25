---
id: F_20261224_1535_retire-websocket-client
title: 退役 WebSocket 兼容客户端并明确南向发送契约
type: F
modules: [southbound, southbound/orchestration, routing, startup]
files: [agent_gateway/routing/agent_client.py, agent_gateway/__init__.py, agent_gateway/southbound/client.py, agent_gateway/southbound/data/websocket.py, agent_gateway/southbound/orchestration/assembly.py, agent_gateway/startup/deployment_profile.py, tests/unit_tests/gateway/test_business_southbound_dispatch.py, tests/unit_tests/gateway/test_agent_client.py, tests/unit_tests/gateway/test_runtime_client_assembly.py]
designs: []
design_note: 沿用 GitCode 议题 477 已确认的第三阶段，未另建独立设计。
author: zhuyutong
author_email: zhuyutong8@huawei.com
---

# 退役 WebSocket 兼容客户端并明确南向发送契约

实施 [#477](https://gitcode.com/openJiuwen/agent-gateway/issues/477) 第三阶段。前两阶段已将[托管连接](F_20261223_1552_adx-websocket-connection.md)和[固定目标编排](F_20261224_1000_enterprise-static-websocket.md)分开。本次取代这两阶段暂时保留旧类的兼容安排。当前约束见[固定目标规约](../specs/southbound/S_03_static-client.md)。

## 决策与影响

原 `WebSocketAgentServerClient` 同时继承连接和编排基类，方法查找优先命中连接的发送方法。移除旧类及其导出后，`WebSocketConnection` 无需提供预处理钩子。固定目标与托管请求仍由各自编排处理专家包。保留 `routing.agent_client` 的其他导出，其中 `_stamp_expert_packages` 仍有跨仓调用，改为复用已有的预处理选择函数。

装配保留扩展返回的对象，读取其声明的目录共享能力，不再按类型覆盖。旧扩展迁移见[升级说明](../../../docs/zh/explanation/architecture.md#扩展升级与客户端选择)。连接日志和重复请求异常的类名前缀随实现更新。

`SouthboundAgentClient` 要求单次和流式两个原生发送入口。流式入口由分发层直接迭代，抽象签名返回异步迭代器。已知内置实现均满足约束。直接实现 `AgentServerClient` 的扩展沿用原接口。未登记的外部扩展仍需自行排查旧类导入和缺失的原生方法。

## 验证

- 基于 `cdd70f8b2`，候选的 `agent_gateway` 和 `tests` 目录树分别为 `d3ac8a9c8`、`4be24710a`。Linux Python 3.11 在独立目录运行 61 个测试文件，1,817 项通过。覆盖三种编排、真实本地 WebSocket、TLS、请求分发、专家包、重连、取消和断连。原来在空预处理钩子中暂停的用例改为等待真实写锁，仍校验拒绝未发请求、不发包和队列清理。
- Windows Python 3.11 在更新基线前对照了 38 个测试文件。基线 `b3385f4b2` 通过 1,351 项，候选通过 1,352 项，增加一项抽象契约检查。两次各有相同的 5 项无法创建符号链接。更新基线后单独重跑 AgentOS 路由模块，271 项通过，2 项仍受同一权限限制。上述用例均在 Linux 通过。
- 加载此版本与 [JiuwenSwarm !13164](https://gitcode.com/openJiuwen/jiuwenswarm/pull/13164) 的 `ed309c33cd`，55 项定向测试通过。确认两个外部 Runtime 客户端仍为具体类。分别缺少任一原生方法的编排子类均无法实例化。JiuwenSwarm 升级依赖前须先合入对应迁移。
- 未替换线上服务，未运行全仓测试。实例使用生命周期归一留在后续阶段。
