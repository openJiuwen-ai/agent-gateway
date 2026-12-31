# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""南向 REST 表与协议包的对拍契约测试。

Gateway 的 ``pod_rest_map.REST_ROUTES`` 是手工维护的静态表，真源在协议包
``e2a.runtime_http_routes``。两边一旦漂移，表现是线上 404 或打到错误动作，
CI 里发现不了。本测试把漂移变成红灯。

方向选择：只做「协议包有 → Gateway 必须能解析出同一网址」，因为 Gateway 允许
对少数方法做特判（``chat.send``/``chat.resume``/``history.get`` 流式变体），
也允许登记协议包尚未发布的方法（见 ``protocol_methods`` 的 shim）。反向
（Gateway 多出协议包没有的）单独用白名单守住，抓的是「单方面加映射」。
"""

from __future__ import annotations

import pytest

from agent_gateway.extensions.runtime_management_extension.pod_rest_map import (
    REST_ROUTES,
    HttpMethodNotHandled,
    _lookup_route,
)

#: Gateway 上的特判路由：不在 REST_ROUTES 里，但 _lookup_route 会给出答案。
_SPECIAL_CASED = frozenset({"chat.send", "chat.resume", "history.get"})

# JiuwenSwarm 的 asset_publish 路由允许的操作（openJiuwen/jiuwenswarm !11991）。
_ASSET_PUBLISH_OPERATIONS = ("describe", "prepare", "commit", "status", "records", "local-status")

#: Gateway 有、协议包还没有的方法。新增项必须写明为什么、以及跟谁对齐。
_GATEWAY_ONLY: dict[str, str] = {
    **dict.fromkeys(
        (f"assets.publish.{operation.replace('-', '_')}" for operation in _ASSET_PUBLISH_OPERATIONS),
        "企业版 SkillHub 发布：AgentServer 已登记 POST /marketplace/asset-publish/{operation}，"
        "协议包登记后移出本白名单",
    ),
    "session.selection.set": (
        "企业版模型选择持久化：前端/北向/南向已对齐 "
        "/sessions/{session_id}/actions/selection；AgentServer ConfigAdapter "
        "已处理 SESSION_SELECTION_SET；协议包尚未登记该 REST 成员"
    ),
    "recommendation.job": (
        "话题/输入框推荐：Gateway 把 prompt_suggestion.* 合成 recommendation.job "
        "南向 POST /sessions/{session_id}/recommendation；协议包尚未登记该 REST 成员"
    ),
    "chat.swarmflow_reply": (
        "SwarmFlow 人工轮回复：AgentServer 侧（jiuwenswarm pod_rest_map + "
        "http_chat）已落地 /chat/{session_id}/actions/swarmflow-reply 并经 "
        "handle_unary 投递 team_manager.interact；协议包尚未登记该成员，"
        "待 agent-protocol 补声明后移出本白名单"
    ),
    "mcp.sources.providers": (
        "企业连接器广场：协议包尚未发布该成员；Gateway 已 shim 枚举并转发，"
        "南向 path 与 Agent /mcp/actions/sources-providers 对齐"
    ),
    "mcp.import_local": (
        "本地 MCP 包导入：同批 jiuwenswarm PR 已在 AgentServer 注册 "
        "POST /mcp/actions/import-local；协议包尚未登记该 REST 成员，"
        "Gateway 先行对齐南向 path"
    ),
    "skills.import_upload": (
        "企业版本地 Skill 上传：Gateway 按 Agent 模板开关做门禁并转发到 "
        "AgentServer 的 multipart 导入端点，协议包尚未把该动作登记为 REST 路由"
    ),
    "session.assets.list": (
        "协议包已定义素材列表方法，尚未登记 HTTP 路由。AgentServer 提供 GET /sessions/{session_id}/assets。"
    ),
    "session.assets.register": (
        "协议包已定义素材登记方法，尚未登记 HTTP 路由。AgentServer 提供 POST /sessions/{session_id}/assets。"
    ),
    "session.assets.rename": (
        "协议包已定义素材改名方法，尚未登记 HTTP 路由。AgentServer 提供 PATCH /sessions/{session_id}/assets/{asset_id}。"
    ),
    "a4p.authorization.pending": (
        "A4P 待授权列表：AgentServer 已提供 GET /a4p/authorization/pending；"
        "协议包 RUNTIME_HTTP_ROUTES 尚未登记，Gateway 先行对齐南向 path"
    ),
    "a4p.authorization.complete": (
        "A4P 授权确认：AgentServer 已提供 POST /a4p/authorization/actions/complete；"
        "协议包尚未登记，Gateway 先行对齐南向 path"
    ),
    "a4p.authorization.reject": (
        "A4P 授权拒绝：AgentServer 已提供 POST /a4p/authorization/actions/reject；"
        "协议包尚未登记，Gateway 先行对齐南向 path"
    ),
    "a4p.authorization.reprepare": (
        "A4P 重新准备授权：AgentServer 已提供 POST /a4p/authorization/actions/reprepare；"
        "协议包尚未登记，Gateway 先行对齐南向 path"
    ),
    "assets.export": (
        "统一资产导出：AgentServer（jiuwenswarm pod_rest_map + assets handler）"
        "已提供 POST /assets/export；协议包 RUNTIME_HTTP_ROUTES 尚未登记，"
        "Gateway 先行对齐南向 path，避免企业版 HTTP 默认传输 404"
    ),
    "assets.import": (
        "统一资产导入：AgentServer 已提供 POST /assets/import；"
        "协议包尚未登记，Gateway 先行对齐南向 path"
    ),
    "cron.sessions.delete": (
        "删除定时任务级联清会话：AgentServer 已提供 DELETE /cron/{cron_id}/sessions；"
        "协议包 RUNTIME_HTTP_ROUTES 尚未登记，Gateway 先行对齐南向 path"
    ),
    "assets.stage_url": (
        "企业版资产 OBS 暂存：AgentServer 已提供 POST /assets/actions/stage-url；"
        "协议包尚未登记，Gateway 先行对齐南向 path"
    ),
    "command.compact.status": (
        "企业版 Web /compact 异步状态查询：AgentServer 已登记 "
        "GET /sessions/{session_id}/commands/compact/{operation_id}；"
        "协议包 RUNTIME_HTTP_ROUTES 尚未登记，待 agent-protocol 补声明后移出本白名单"
    ),
    "workspace.quota_policy.refresh": (
        "工作区配额策略缓存刷新：AgentServer 已提供 "
        "POST /workspace/quota-policies/refresh，Gateway 策略投影变更后南向通知；"
        "协议包 RUNTIME_HTTP_ROUTES 尚未登记该 REST 成员"
    ),
    "permissions.session.authorization_mode.get": (
        "企业版会话授权模式读取：AgentServer 已提供 GET /permissions/session-authorization-mode"
        "（jiuwenswarm pod_rest_map）；协议包尚未登记该 REST 成员，Gateway 先行对齐南向 path"
    ),
    "permissions.session.authorization_mode.set": (
        "企业版会话授权模式设置：AgentServer 已提供 POST /permissions/session-authorization-mode"
        "（jiuwenswarm pod_rest_map）；协议包尚未登记该 REST 成员，Gateway 先行对齐南向 path"
    ),
}

#: 协议包仍声明、Gateway 已下线的方法。新增项必须写明为什么、以及何时移除。
_DEPRECATED_PROTOCOL_ROUTES: dict[str, str] = {
    "hub.expert_packages.catalog": (
        "package-allowlists 管理目录已日落，Gateway 不再转发；钉住的协议包仍声明该路由，"
        "升级到已删除该声明的 openjiuwen-e2a 时移除本项"
    ),
}


def _protocol_routes() -> dict[str, tuple[str, str]]:
    from e2a.runtime_http_routes import RUNTIME_HTTP_ROUTES

    return {row.method: (row.verb, row.path) for row in RUNTIME_HTTP_ROUTES}


def _protocol_stream_routes() -> dict[str, tuple[str, str]]:
    from e2a.runtime_http_routes import RUNTIME_HTTP_STREAM_OVERRIDES

    return {row.method: (row.verb, row.path) for row in RUNTIME_HTTP_STREAM_OVERRIDES}


@pytest.fixture()
def enterprise_edition(monkeypatch):
    """按企业版（可解析路由的超集）语义跑对拍。

    团队控制面方法只在企业版开放（个人版既不登记协议枚举也不给南向路由），
    所以契约测试用企业版口径，避免把有意为之的版本隔离当成漂移。
    """
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")


def test_every_protocol_route_is_resolvable_by_gateway(enterprise_edition):
    """协议包声明的网址，Gateway 必须能组装出同一 verb + path。"""
    declared = _protocol_routes()
    missing: list[str] = []
    mismatched: list[tuple[str, object, object]] = []

    for method, expected in sorted(declared.items()):
        if method in _DEPRECATED_PROTOCOL_ROUTES:
            continue
        # team.list 额外有目录态 GET /teams（params 无 session_id 时），协议表只
        # 登记会话态；对拍会话态时显式给业务 session_id。
        params = {"session_id": "contract-probe"} if method == "team.list" else None
        try:
            actual = _lookup_route(method, is_stream=False, params=params)
        except HttpMethodNotHandled:
            missing.append(method)
            continue
        if actual != expected:
            mismatched.append((method, actual, expected))

    assert not missing, (
        "以下协议包已声明的方法在 Gateway 里没有南向路由，runtime 模式会回 "
        f"HTTP_METHOD_NOT_HANDLED：{missing}\n"
        "修法：在 pod_rest_map._ROUTE_ROWS 补对应行（path 照抄协议表）。"
    )
    assert not mismatched, (
        "以下方法的南向网址与协议包不一致（会 404 或打到错误动作）："
        f"{mismatched}"
    )


def test_protocol_stream_overrides_are_honoured(enterprise_edition):
    """协议包的流式覆盖网址（如 history.get）必须与 Gateway 特判一致。"""
    for method, expected in _protocol_stream_routes().items():
        assert _lookup_route(method, is_stream=True) == expected, method


@pytest.mark.parametrize("operation", _ASSET_PUBLISH_OPERATIONS)
def test_asset_publish_routes_match_agent_server(enterprise_edition, operation):
    method = f"assets.publish.{operation.replace('-', '_')}"
    assert _lookup_route(method, is_stream=False) == ("POST", f"/marketplace/asset-publish/{operation}")


def test_gateway_does_not_invent_protocol_routes(enterprise_edition):
    """Gateway 不应单方面声明协议包没有的方法。

    失败时二选一：让协议包补声明（两仓配套提交），或用 ``_GATEWAY_ONLY``
    显式登记并写清原因。
    """
    declared = set(_protocol_routes())
    invented = {
        method
        for method in REST_ROUTES
        if method not in declared and method not in _SPECIAL_CASED
        and method not in _GATEWAY_ONLY
    }
    assert not invented, (
        f"以下方法只在 Gateway 侧声明、协议包没有：{sorted(invented)}\n"
        "runtime 模式发过去会 404。请在 _GATEWAY_ONLY 登记原因，或撤回映射。"
    )


def test_gateway_only_allowlist_has_no_stale_entries(enterprise_edition):
    """白名单要能自我清理：协议包补上声明后必须从白名单删掉。"""
    declared = _protocol_routes()
    stale = sorted(method for method in _GATEWAY_ONLY if method in declared)
    assert not stale, (
        f"协议包已声明这些方法，应从 _GATEWAY_ONLY 移除：{stale}"
    )


def test_deprecated_protocol_routes_have_no_stale_entries():
    """协议包删掉声明后，豁免必须同步删掉。"""
    declared = _protocol_routes()
    stale = sorted(method for method in _DEPRECATED_PROTOCOL_ROUTES if method not in declared)
    assert not stale, (
        f"协议包已不再声明这些方法，应从 _DEPRECATED_PROTOCOL_ROUTES 移除：{stale}"
    )


@pytest.mark.parametrize("method", sorted(_DEPRECATED_PROTOCOL_ROUTES))
def test_deprecated_protocol_routes_are_retired_in_gateway(enterprise_edition, method):
    with pytest.raises(HttpMethodNotHandled):
        _lookup_route(method, is_stream=False)


@pytest.mark.parametrize("method", sorted(_GATEWAY_ONLY))
def test_gateway_only_entries_are_documented(method):
    """白名单条目必须带非空理由，避免变成垃圾桶。"""
    reason = _GATEWAY_ONLY[method].strip()
    assert len(reason) >= 20, f"{method} 的白名单理由太短，写清原因与跟进方"
