---
id: F_20261230_1614_enterprise-session-authorization-mode-routes
title: 企业版会话授权模式的北向路由与转发登记
type: F
author: yuzengjie01
author_email: yuzengjie@huawei.com
modules: [channel_manager/web, common, southbound]
files:
  - agent_gateway/common/protocol_methods.py
  - agent_gateway/channel_manager/web/app_web_handlers.py
  - agent_gateway/channel_manager/web/http_routes/mapped.py
  - agent_gateway/southbound/data/rest_map.py
  - tests/unit_tests/gateway/test_session_authorization_mode_routes.py
  - tests/unit_tests/extensions/test_southbound_route_contract.py
  - tests/_support/contract_baselines/http_openapi.json
designs: []
design_note: 只登记两个既有 RPC 的路由与转发，无独立设计；方法语义与契约见 jiuwenswarm 仓设计 D-20261230-1526-enterprise-session-authorization-mode。
---

# 企业版会话授权模式的北向路由与转发登记

## 决策与范围

企业版会话页用 `permissions.session.authorization_mode.get` 和 `permissions.session.authorization_mode.set`
读取、切换当前会话的「默认权限 / 完全授权」。两个方法由 AgentServer 处理。本仓的转发登记和北向路由此前都没有它们，
而企业版默认经 Gateway 走 HTTP，所以请求到不了 AgentServer。

本次按既有做法补齐三处，不改变任何已有方法的行为：

- `common/protocol_methods.py`：协议包尚未发布这两个成员，按与 Agent 侧 `message.py` 同名同值的方式登记。
- `channel_manager/web/app_web_handlers.py`：与其它 `permissions.*` 方法一样登记转发。`_PermReq` 改为从
  `protocol_methods` 取值，才能引用补齐的成员。转发入口本来就会附带连接级的路由身份，
  Agent 侧的身份归属校验因此能拿到完整的 user、group、bot，本仓不需要另外透传。
- `http_routes/mapped.py` 与 `southbound/data/rest_map.py`：登记 `GET` 和 `POST /permissions/session-authorization-mode`，
  路径与 jiuwenswarm 的 `pod_rest_map.py` 一致。`GET` 的 `session_id` 取自查询串，`POST` 的取自请求体；
  南向请求都带 `X-Session-Id`。

路由与其它 `permissions.*` 路由一样不按 edition 区分挂载。非企业版的调用由 AgentServer 返回 `FORBIDDEN`。

## 验证

2026-12-30，基线 `79b941aa1` 与本项候选，Windows、Python 3.11.4。定向用例在本仓环境中运行。
扩大范围的回归在本仓环境建成之前运行，借用 jiuwenswarm 的虚拟环境，`PYTHONPATH` 指向本仓源码。

- `tests/unit_tests/gateway/test_session_authorization_mode_routes.py`：两条路由在北向路由表中挂载、方法名可解析，
  南向请求的动词、路径、`X-Session-Id` 与请求体符合预期。4 项在基线上不存在，候选全部通过。
- 新增用例与 `test_southbound_route_contract.py`、`test_web_http.py`、`test_forward_method_reachability.py` 合计 235 项通过。
  OpenAPI 契约基线新增这两个路由对应的 66 行。
- `tests/unit_tests/extensions`、`tests/unit_tests/gateway`、`tests/unit_tests/common`、`tests/unit_tests/test_web_http.py`
  与 `tests/unit_tests/channel`：10513 项通过，45 项失败、4 项错误。对干净的基线重跑这些失败所在的文件，
  同样是 45 项失败、4 项错误，逐用例一致，各有一项与本次改动无关的用例在两次运行中互换，属于偶发。
  `test_openjiuwen_fs_rwlock_patch.py` 在本机会挂起，本轮未运行。

未执行：经真实 Gateway 与 AgentServer 的企业版联调。本机无法运行该链路，需要在测试环境确认
「经网关切换档位后，首条消息按所选模式执行」。
