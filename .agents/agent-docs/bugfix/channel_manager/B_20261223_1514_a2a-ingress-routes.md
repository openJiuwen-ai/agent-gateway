---
id: B_20261223_1514_a2a-ingress-routes
title: 个人版 Web 路由目录仍列出已移除的 A2A 入站管理操作
type: B
author: mingo007
author_email: maoqiming1@huawei.com
modules:
  - agent_gateway/channel_manager/web
files:
  - agent_gateway/channel_manager/web/http_routes/mapped.py
  - tests/_support/contract_baselines/http_openapi.json
  - tests/unit_tests/gateway/test_web_http_edition_mount.py
designs: []
design_note: 清理已无后端实现的 Web 映射，不改变独立 A2A 协议服务或出站能力。
---

# 个人版 Web 路由目录仍列出已移除的 A2A 入站管理操作

## 现象与根因

个人版默认不挂载整套 Web 管理 API，但显式调用 `register_web_http_api_routes(..., enterprise=False)` 时，
`SETTINGS_ROUTES` 仍会注册六个没有处理器的 `a2a.ingress.*` 操作。`/api/v1/catalog` 和 OpenAPI 也会列出它们。
企业版通过额外过滤排除这些路由，原有测试则要求个人版保留它们。

## 决策与替代方案

从共享映射表删除这六个操作和企业版的专用过滤逻辑。只改目录或快照会留下可调用的 HTTP 路径；
保留映射再按版本过滤也会让直接消费共享表的调用方看到无效接口。独立 A2A 协议入口和出站调度不使用这组映射。

## 验证

- 修复前，版本映射断言和新增的个人版目录回归均失败；修复后通过。OpenAPI 仅删除五个路径上的六个操作。
- 使用 FastAPI TestClient 显式注册个人版和企业版，确认目录与 OpenAPI 均不再列出旧路径，六种请求均返回 404，未触发 RPC 转发。
- Web HTTP、版本挂载、团队与资产路由、A2A 入站与出站定向测试共 264 通过，1 项因缺少 wave 4 gateway ops 跳过。

Refs #121，!1170。
