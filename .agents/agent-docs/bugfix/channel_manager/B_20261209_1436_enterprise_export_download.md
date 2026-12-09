---
id: B_20261209_1436_enterprise_export_download
title: 企业版资产导出下载 400/502，且 HTTP 北向仅企业版挂载
type: B
author: whds5279
author_email: 2755136018@qq.com
modules:
  - agent_gateway/channel_manager/web
  - agent_gateway/southbound/data
files:
  - agent_gateway/channel_manager/web/enterprise_files.py
  - agent_gateway/channel_manager/web/http_routes/mapped.py
  - agent_gateway/southbound/data/rest_map.py
  - tests/unit_tests/gateway/test_enterprise_files.py
  - tests/unit_tests/gateway/test_web_http_edition_mount.py
  - tests/unit_tests/extensions/test_southbound_route_contract.py
designs: []
design_note: 企业平面 download 按 token/url 分流，缺路由三元组改为 400，资产 HTTP 北向只在企业版挂载。
---

# 企业版资产导出下载 400/502，且 HTTP 北向仅企业版挂载

## 现象与影响

企业用户面导出资产后，浏览器 GET `/file-api/download?token=…` 先返回 400 `invalid_download_url`。token 分流到 `serve_verified_download` 之后，又返回 502，日志为 `Agent routing identity is required`。

个人版不走这条 HTTP 北向。个人版默认 WebSocket，导出与 path token 下载已经打通。

## 根因与修复决策

1. 企业 runtime 不挂 `container_file_http` 的 token 下载；导出签发的是 `verified_asset_v1` token，不是 OBS `url`。`enterprise_files.download` 在 `token` 且 kind 为 `verified_asset_v1` 时走 `serve_verified_download`；没有 token 时仍走 OBS `url`。
2. 南向 `file.download_verified_chunk` 需要完整 `group_id` / `bot_id` / `user_id`。短效 URL 须携带三元组；不全时本入口返回 400 `routing_identity_required`。签发侧见 jiuwenswarm `B_20261209_1453_enterprise_export_download_routing_triple`。
3. 企业版默认 HTTP：北向挂载 `POST /assets/export`、`POST /assets/import`；个人版 HTTP 不挂这两条（`_ENTERPRISE_HTTP_ONLY_ASSET_METHODS`），个人版继续走 WebSocket。南向 `rest_map` 两边共用同一 AgentServer 路径。

## 回归证据与适用范围

- 本机 UT：`tests/unit_tests/gateway/test_enterprise_files.py`、`tests/unit_tests/extensions/test_southbound_route_contract.py`、`tests/unit_tests/gateway/test_web_http_edition_mount.py`。
- 未验证：部署节点企业用户面「导出 → 下载 zip」与 OBS `?url=` 联调。旧 token 只有 `user_id`，须重新导出。

## 遗留与后续

已发出的、仅含 `user_id` 的 token 链接会 400。ADX（`managed_routing`）若同时挂 container 与 enterprise 同路径，FastAPI 先注册生效；本集群为 runtime，未改挂载顺序。
