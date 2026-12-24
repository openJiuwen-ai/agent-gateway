---
id: B_20261223_1507_user_plane_expert_http_conflict
title: 用户面创建专家被管理面路由截获导致 422
type: B
author: whds5279
author_email: 2755136018@qq.com
modules:
  - enterprise
  - common
  - channel_manager/web
files:
  - agent_gateway/common/expert_http_routes.py
  - agent_gateway/enterprise/capabilities/experts/http_routes.py
  - agent_gateway/enterprise/http_route_guard.py
  - agent_gateway/enterprise/plane.py
  - tests/unit_tests/gateway/test_expert_http_routes_contract.py
  - tests/unit_tests/gateway/test_web_http_edition_mount.py
  - tests/unit_tests/gateway/test_enterprise_link_mtls.py
  - tests/unit_tests/gateway/test_enterprise_expert_http_plane_conflict.py
designs: []
design_note: 依据已评审修订方案，只改本分支新增且与管理面冲突的用户面路径，不改管理面同步契约。
---

# 用户面创建专家被管理面路由截获

## 现象与影响

企业版用户面 Web 手动创建专家时，用户面页面脚本向用户面 Gateway 发送 `POST /api/v1/agent-templates`，Gateway 返回 422。同一冲突还会让用户删除自己的专家时落到管理面 `DELETE /api/v1/agent-templates/{template_id}`。问题只出现在本地分支 `feat/enterprise-expert-self-create`。

## 关联设计与当前契约

无独立设计文档。当前路径契约见 [S_02_user_plane_expert_http](../../specs/enterprise/S_02_user_plane_expert_http.md)。管理面同步路径保持不变。

## 根因与修复决策

企业版 Gateway 把管理面路由和用户面路由挂在同一 FastAPI 应用上。管理面先注册，Starlette 取第一个完整匹配。用户面后来新增的 `POST /agent-templates` 与 `DELETE /agent-templates/{id}` 和管理面同步接口重合，请求进了管理面处理器。管理面创建模型必填 `template_id`、`template_name`，用户面表单没有这两项，于是 422。

采用方案 A1：用户面创建改为 `POST /agent-templates/actions/create`，删除改为 `POST /agent-templates/{id}/actions/delete`。不改管理面契约，也不把整组专家路由改成 `/expert-templates`。企业平面挂载完成后递归展开 `_IncludedRouter` 并断言 `(方法, 路径)` 唯一。

用户面 `jiuwenswarm` 前端 `webHttpClient.ts` 同步将 `agent_templates.create` / `agent_templates.delete` 映射更新为上述路径（`update` 仍为 `PUT /agent-templates/{id}`），个人版走 WebSocket 不受影响。

## 回归证据与适用范围

本机 `agent-gateway/.venv`，命令：

```bash
./.venv/Scripts/python.exe -m pytest \
  tests/unit_tests/gateway/test_expert_http_routes_contract.py \
  tests/unit_tests/gateway/test_web_http_edition_mount.py \
  tests/unit_tests/gateway/test_enterprise_expert_http_plane_conflict.py \
  -q --no-cov
```

结果：10 passed。冲突回归用真实 `build_web_channel_app()` 组装企业版应用：用户面创建、删除到达 `_unary`，管理面创建处理器仅在管理面路径上被调用。

`tests/unit_tests/gateway/test_enterprise_link_mtls.py` 已补新路径断言，但本机 Windows 上该文件里启动真实监听的用例在改动前基线即失败（`ConnectTimeout` / WebSocket `IncompleteReadError`），不以本机这次失败判定逻辑错误。需在部署节点复核。

未验证：`whd` 部署后的创建、编辑、删除；jiuwenswarm 钉住的 agent-gateway 版本仍暂缓。

## 防错模式与资料同步

用户面与管理面共用统一 HTTP 面时，新增路径必须先与对端已注册的 `(方法, 路径)` 比较。守卫必须展开 include 路由并补前缀。已写入 S_02。

## 遗留与后续

- 管理面同步接口在未强制链路 mTLS 时可被用户面入口直接调用，属 `origin/develop` 存量问题，单独立项。
- jiuwenswarm 钉住 agent-gateway `e5d59d94a`，本地验证完成后再决定是否更新。
