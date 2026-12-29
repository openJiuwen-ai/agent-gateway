---
id: F_20261223_1340_web-forward-method-sets
title: Web 强制转发和转发后跳过本地处理的清单共用同一组方法
type: F
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
designs: []
design_note: 只调整 Web 模块内常量构造，保留 Web 和 ACP 的方法集合、版本过滤和本地分发规则。
---

# Web 强制转发和转发后跳过本地处理的清单共用同一组方法

2026-12-23，Refs #121。首次记录两份 Web 转发清单的维护方式。

## 决策

`application/web.py` 和 `application/tui_acp.py` 的 ACP 装配分别使用这两份集合。
是否强制转发和转发后是否跳过本地处理是两个判断。原先两份清单重复登记了数百个方法，
各自还要做一次个人版团队控制过滤。现在只维护一份共同的纯转发清单，过滤一次再分别补上差集。

保留仅在强制转发清单中的 19 个聊天、历史、调度和 issue 方法。不能直接把另一份清单当作子集，
其中 `external_cli.detect` 和 `external_cli.codex_install_status` 已注册本地处理器，
强制转发会改变这两个方法的处理位置。两个既有常量仍为 `frozenset`，不改实际调用方。

## 验证

Windows / Python 3.14，基线 `25f42ec81`，优先加载锁定的 agent-core 和 agent-protocol 源码。
独立解释器按版别逐项比对基线和候选的两份常量，成员与类型均相同。个人版 265 / 248，
企业版 272 / 255，七个团队控制方法只在企业版出现。新增回归在原实现上随转发和 CLI 用例通过 39 项。

运行 Web 处理器、ACP 未知方法、转发可达性、客户端和 MCP 应用转发、Web 路由与模式、compact 状态、
持久绑定及技能上传测试。Windows 默认编码下，两边均有 9 项持久绑定测试读文件时报 GBK 解码错误；
设 `PYTHONUTF8=1` 后基线 445 通过、候选 446 通过。候选消息追踪中的单次响应写出及关闭追踪的流投递
集成测试另有 31 项通过。未跑全仓及外部 AgentServer 联调。
