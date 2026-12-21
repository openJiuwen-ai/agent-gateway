---
id: B_20261221_1122_team-catalog-quota-deleted-session
title: 企业版团队目录态 team.list 被网关亲和号带入会话分支
type: B
author: zmingh
author_email: sicilyzhu@foxmail.com
modules:
  - agent_gateway/southbound/data
files:
  - agent_gateway/southbound/data/rest_map.py
  - tests/unit_tests/gateway/test_rest_map_team_list.py
  - tests/unit_tests/extensions/test_southbound_route_contract.py
designs: []
design_note: 无独立 D，跨两仓定点修复；Worker 侧分发与生命周期守卫见 jiuwenswarm B_20261221_1122_team-catalog-quota-deleted-session。
---

# 企业版团队目录态 team.list 被网关亲和号带入会话分支

## 故障现象

企业版（镜像 `0.1.0.beta01`）网页端新建任务与团队面板：新建任务报「配额状态不可用」，团队面板报「配额状态不可用：session was permanently deleted」与「部分团队数据加载失败，已显示可获取的数据」。目录态 `team.list` 没有业务会话号，却被网关附带的共享路由亲和号（已永久删除）送入会话路径，与 Worker 侧缺陷叠加。

## 根因

1. `agent_gateway/southbound/data/rest_map.py` 的 `REST_ROUTES` 中 `team.list` 只登记会话路径 `GET /sessions/{session_id}/teams`，目录态没有 `GET /teams` 路由；`_lookup_route` 也不接收业务 `params`，无法按目录/会话分流。
2. `assemble_rest_request` 只要信封带回 `session_id` 且 `params` 没填，就无条件回填；目录态请求因此把网关亲和号写进 query，让下游误入会话分支并触发已删除会话拦截。
3. `declared_http_routes` 只声明会话路径，协议对拍测试也未区分 `team.list` 的两种调用态。

## 通俗根因（G1）

网关像快递分拣员：只要单子上有「访客登记号」，不管收件人要的是不是公共公告栏，一律塞进「按户投递」通道。公告栏本应走公共目录通道，分拣员却把它转到了已搬走住户的信箱，于是团队面板和新任务配额一起被卡住。一句话：目录请求被网关的信封亲和号错分到会话路由，且目录路由本身缺失。

## 修复方案与通俗解释（G2）

采用与 Worker 侧配套的定点小改

- 新增目录态常量 `_TEAM_LIST_CATALOG_ROUTE = ("GET", "/teams")`，会话态 `_TEAM_LIST_SESSION_ROUTE` 直接复用 `REST_ROUTES["team.list"]`（`rest_map.py:511-514`），`declared_http_routes` 同时登记两条 URL（`:528`）。
- `_lookup_route` 接收 `params`：`team.list` 仅当业务 `params.session_id` 非空时走会话路径，否则走目录路径（`:548-553`）。
- `assemble_rest_request` 仅对目录态 `team.list` 移除 `params.session_id`（含空串/空白）并不回填信封 `session_id`、同时移除透传的 `X-Session-Id` 头（`:639-668`）；其他路由保持原有信封回填行为（含无占位符路由），不扩大影响面。
- 协议对拍测试 `test_southbound_route_contract.py:132-136` 对 `team.list` 显式传业务 `session_id` 校验会话态；个人版 `enterprise_only_denial` 与 `TEAM_CONTROL_METHODS` 门禁未改，个人版 `team.quota.get` 仍不处理。

## 测试与验证（G3）

涉及测试调整：新增 `tests/unit_tests/gateway/test_rest_map_team_list.py`（4 个函数 6 例），覆盖目录态忽略信封亲和号且 query 不含 `session_id`、不发送 `X-Session-Id`、两条路由均有声明；空串/空白业务 `session_id` 走目录态且 query 为空；显式 `params.session_id` 走会话路由；非占位路由 `chat.send` 仍按信封回填 `session_id`。修改协议对拍测试显式传业务会话号。个人版门禁由既有用例（`test_forward_method_reachability.py`、`test_enterprise_team_methods_single_source.py`）覆盖，不重复新增。


```bash
python3 -m pytest -o addopts= -o asyncio_mode=auto -p no:warnings \
  tests/unit_tests/gateway/test_rest_map_team_list.py \
  tests/unit_tests/extensions/test_southbound_route_contract.py \
  tests/unit_tests/gateway/test_pod_rest_map_identity.py \
  tests/unit_tests/gateway/test_team_route_binding.py \
  tests/unit_tests/gateway/test_inbound_business_method_route.py
```

结果 `90 passed`

## 网页复验（G4）

- 用户在部署环境网页端复验新建任务配额与团队面板显示正常（OK）。
- API 级复核（联动补丁 Worker）：带已删除会话头的 `GET /api/v1/teams/quota`、`GET /api/v1/teams` 均 `200` 且 `ok:true`；不携带 `X-Session-Id` 头调用 `GET /api/v1/teams` 同样 `200` 且 `ok:true`；显式已删除会话路径 `/api/v1/sessions/shared_user_userz/teams` 仍返回 `NOT_FOUND`。gateway 新 Pod `/api/v1/health` 为 `ready`。
