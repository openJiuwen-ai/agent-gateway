# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""compact / mcp 命令北向路由、catalog 与命令目录企业版过滤。

四条路由（commands.list / command.compact / command.compact.status / command.mcp）
并入 MAPPED_ROUTES 真源分组并进 catalog；命令目录请求 bind_session_param=False 不占
会话名额。企业版目录按模板勾选过滤并返回 allowed_args，个人版不过滤、不带该字段。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from starlette.requests import Request

from agent_gateway.channel_manager.web import app_web_handlers
from agent_gateway.channel_manager.web import slash_command_guard as guard
from agent_gateway.channel_manager.web.app_web_handlers import (
    WebHandlersBindParams,
    _register_web_handlers,
)
from agent_gateway.channel_manager.web.http_routes.mapped import (
    MAPPED_ROUTES,
    WORKSPACE_ROUTES,
    catalog_entries,
    mapped_routes_for_edition,
    validate_mapped_routes,
)
from agent_gateway.channel_manager.web.web_http_routes import (
    _params_from_mapped_route,
    _register_mapped_routes,
)
from agent_gateway.enterprise.config.effective import loader as enterprise_loader
from agent_gateway.message_handler.command_parser.slash_command import (
    list_builtin_commands,
)

_COMMAND_ROWS = (
    ("GET", "/commands", "commands.list"),
    ("POST", "/sessions/{session_id}/commands/compact", "command.compact"),
    ("GET", "/sessions/{session_id}/commands/compact/{operation_id}", "command.compact.status"),
    ("POST", "/sessions/{session_id}/commands/mcp", "command.mcp"),
)


def _set_edition(monkeypatch: pytest.MonkeyPatch, enterprise: bool) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)


@pytest.fixture
def fetchers(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    instance = AsyncMock(return_value=None)
    template = AsyncMock(return_value=None)
    monkeypatch.setattr(enterprise_loader, "fetch_instance_agent_resource", instance)
    monkeypatch.setattr(enterprise_loader, "fetch_agent_template_row", template)
    return SimpleNamespace(instance=instance, template=template)


# ── 路由表 / catalog / 双版本挂载 ─────────────────────────────


def test_command_routes_live_in_workspace_group() -> None:
    grouped = {(r.http_method, r.path): r for r in WORKSPACE_ROUTES}
    for verb, path, method in _COMMAND_ROWS:
        assert (verb, path) in grouped
        assert grouped[(verb, path)].rpc_method == method


def test_command_routes_in_mapped_routes_and_unique() -> None:
    validate_mapped_routes()
    mounted = {(r.http_method, r.path, r.rpc_method) for r in MAPPED_ROUTES}
    assert set(_COMMAND_ROWS) <= mounted


@pytest.mark.parametrize("enterprise", [False, True])
def test_command_routes_mount_for_both_editions(enterprise: bool) -> None:
    mounted = {
        (r.http_method, r.path, r.rpc_method)
        for r in mapped_routes_for_edition(enterprise=enterprise)
    }
    assert set(_COMMAND_ROWS) <= mounted


def test_commands_list_does_not_bind_session() -> None:
    row = next(r for r in MAPPED_ROUTES if r.rpc_method == "commands.list")
    assert row.bind_session_param is False
    assert row.query_keys == ("work_mode",)


def test_compact_routes_bind_path_session() -> None:
    compact = next(r for r in MAPPED_ROUTES if r.rpc_method == "command.compact")
    assert compact.bind_session_param is True
    assert compact.accept_body is True
    assert compact.path_to_param == {"session_id": "session_id"}
    status = next(r for r in MAPPED_ROUTES if r.rpc_method == "command.compact.status")
    assert status.bind_session_param is True
    assert status.path_to_param == {"session_id": "session_id", "operation_id": "operation_id"}


def test_mcp_route_binds_path_session() -> None:
    mcp = next(r for r in MAPPED_ROUTES if r.rpc_method == "command.mcp")
    assert mcp.bind_session_param is True
    assert mcp.accept_body is True
    assert mcp.path_to_param == {"session_id": "session_id"}


@pytest.mark.parametrize("enterprise", [False, True])
def test_catalog_lists_command_routes(enterprise: bool) -> None:
    rows = catalog_entries(routes=mapped_routes_for_edition(enterprise=enterprise))
    paths = {row["path"] for row in rows}
    for verb, path, _method in _COMMAND_ROWS:
        assert f"/api/v1{path}" in paths


@pytest.mark.parametrize("enterprise", [False, True])
def test_http_routes_registered(enterprise: bool) -> None:
    app = FastAPI()
    _register_mapped_routes(
        app, SimpleNamespace(), mapped_routes_for_edition(enterprise=enterprise)
    )
    paths = {getattr(r, "path", None) for r in app.routes}
    for _verb, path, _method in _COMMAND_ROWS:
        assert f"/api/v1{path}" in paths


# ── 参数映射 ─────────────────────────────────────────────────


def _request(method: str, path: str, path_params: dict, query: bytes = b"") -> Request:
    return Request({
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path,
        "raw_path": path.encode("ascii"), "query_string": query,
        "headers": [], "path_params": path_params,
        "client": ("127.0.0.1", 1234), "server": ("testserver", 80),
    })


@pytest.mark.asyncio
async def test_commands_list_params_take_work_mode_query() -> None:
    row = next(r for r in MAPPED_ROUTES if r.rpc_method == "commands.list")
    params = await _params_from_mapped_route(
        _request("GET", "/api/v1/commands", {}, b"work_mode=agent"), row
    )
    assert params["work_mode"] == "agent"
    assert "session_id" not in params


@pytest.mark.asyncio
async def test_compact_status_params_take_path_ids() -> None:
    row = next(r for r in MAPPED_ROUTES if r.rpc_method == "command.compact.status")
    params = await _params_from_mapped_route(
        _request(
            "GET", "/api/v1/sessions/sess-1/commands/compact/cmp_01",
            {"session_id": "sess-1", "operation_id": "cmp_01"},
        ),
        row,
    )
    assert params["session_id"] == "sess-1"
    assert params["operation_id"] == "cmp_01"


@pytest.mark.asyncio
async def test_mcp_params_take_path_session_and_body_action() -> None:
    row = next(r for r in MAPPED_ROUTES if r.rpc_method == "command.mcp")
    request = _request(
        "POST", "/api/v1/sessions/sess-1/commands/mcp", {"session_id": "sess-1"},
    )
    params = await _params_from_mapped_route(
        request, row, {"action": "show", "name": "jira"},
    )
    assert params["session_id"] == "sess-1"
    assert params["action"] == "show"
    assert params["name"] == "jira"
    # body 里写了 session_id 也被路径值覆盖
    params = await _params_from_mapped_route(
        request, row, {"session_id": "other", "action": "list"},
    )
    assert params["session_id"] == "sess-1"
    assert params["action"] == "list"


# ── 命令目录过滤（函数级）─────────────────────────────────────


@pytest.mark.asyncio
async def test_filter_keeps_checked_compact_with_empty_allowed_args(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"data": {"slash_commands": {"compact": []}}}
    payload = list_builtin_commands({})
    out = await guard.filter_commands_for_enterprise(payload, {"routing": {"bot_id": "bot-1"}})
    assert [c["name"] for c in out["commands"]] == ["compact"]
    assert out["commands"][0]["allowed_args"] == []


@pytest.mark.asyncio
async def test_filter_keeps_checked_mcp_with_allowed_args(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {
        "data": {"slash_commands": {"mcp": ["show", "list_tools", "bogus"]}}
    }
    payload = list_builtin_commands({})
    out = await guard.filter_commands_for_enterprise(payload, {"routing": {"bot_id": "bot-1"}})
    assert [c["name"] for c in out["commands"]] == ["mcp"]
    # list_tools 跟随 show 勾选、不单独登记；bogus 不在可勾选参数里，均被忽略
    assert out["commands"][0]["allowed_args"] == ["show"]


@pytest.mark.asyncio
async def test_filter_ignores_unknown_config_entries(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {
        "data": {"slash_commands": {"mcp": ["list"], "compact": [], "bogus": []}}
    }
    payload = list_builtin_commands({})
    out = await guard.filter_commands_for_enterprise(payload, {"routing": {"bot_id": "bot-1"}})
    assert [c["name"] for c in out["commands"]] == ["compact", "mcp"]
    by_name = {c["name"]: c for c in out["commands"]}
    assert by_name["mcp"]["allowed_args"] == ["list"]


@pytest.mark.asyncio
async def test_filter_empty_when_unchecked_or_unavailable(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"data": {"slash_commands": {}}}
    payload = list_builtin_commands({})
    out = await guard.filter_commands_for_enterprise(payload, {"routing": {"bot_id": "bot-1"}})
    assert out == {"commands": []}
    fetchers.template.side_effect = RuntimeError("db down")
    out = await guard.filter_commands_for_enterprise(payload, {"routing": {"bot_id": "bot-1"}})
    assert out == {"commands": []}


# ── _commands_list handler：企业 / 个人 ───────────────────────


class _FakeWebChannel:
    def __init__(self):
        self.channel_id = "web"
        self.methods = {}
        self.responses = []

    def register_method(self, name, handler, *, local_only=False):
        self.methods[name] = handler

    def on_connect(self, handler):
        pass

    def on_disconnect(self, handler):
        pass

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None):
        self.responses.append({"id": req_id, "ok": ok, "payload": payload, "error": error, "code": code})

    async def routing_keys_for_ws(self, ws):
        return []

    @staticmethod
    def connection_user_id(ws):
        return None

    def a4p_pending_routes(self, routes, *, ws, session_id):
        return set()

    def forget_a4p_route(self, route, request_id):
        pass

    def record_a4p_rebound(self, session_id, ws_id):
        pass

    def clear_a4p_rebound(self, session_id):
        pass


def _bind() -> _FakeWebChannel:
    channel = _FakeWebChannel()
    _register_web_handlers(WebHandlersBindParams(channel=channel))
    return channel


@pytest.mark.asyncio
async def test_commands_list_personal_not_filtered(monkeypatch, fetchers):
    _set_edition(monkeypatch, False)
    fetchers.template.side_effect = AssertionError("personal must not read config")
    channel = _bind()
    await channel.methods["commands.list"](object(), "req", {}, None)
    resp = channel.responses[-1]
    assert resp["ok"] is True
    names = [c["name"] for c in resp["payload"]["commands"]]
    assert names == ["fork", "compact", "mcp", "plan", "goal", "persist", "extension"]
    assert all("allowed_args" not in c for c in resp["payload"]["commands"])


@pytest.mark.asyncio
async def test_commands_list_enterprise_checked_compact(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"data": {"slash_commands": {"compact": []}}}
    channel = _bind()
    await channel.methods["commands.list"](
        object(), "req", {}, None, metadata={"routing": {"bot_id": "bot-1"}}
    )
    resp = channel.responses[-1]
    assert resp["ok"] is True
    assert [c["name"] for c in resp["payload"]["commands"]] == ["compact"]
    assert resp["payload"]["commands"][0]["allowed_args"] == []
    fetchers.instance.assert_awaited_once_with("bot-1")


@pytest.mark.asyncio
async def test_commands_list_enterprise_unchecked_empty(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"data": {"slash_commands": {}}}
    channel = _bind()
    await channel.methods["commands.list"](
        object(), "req", {}, None,
        metadata={"routing": {"bot_id": "bot-1"}},
    )
    assert channel.responses[-1]["payload"] == {"commands": []}


@pytest.mark.asyncio
async def test_commands_list_enterprise_config_failure_empty(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.side_effect = RuntimeError("db down")
    channel = _bind()
    await channel.methods["commands.list"](
        object(), "req", {}, None,
        metadata={"routing": {"bot_id": "bot-1"}},
    )
    assert channel.responses[-1]["ok"] is True
    assert channel.responses[-1]["payload"] == {"commands": []}


@pytest.mark.asyncio
async def test_commands_list_ignores_injected_params_identity(monkeypatch, fetchers):
    """params 注入 agent_template_id/bot_id 不改变目录：身份只认 metadata。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"data": {"slash_commands": {}}}
    channel = _bind()
    await channel.methods["commands.list"](
        object(), "req",
        {"agent_template_id": "tpl-evil", "bot_id": "bot-evil"}, None,
        metadata={"routing": {"bot_id": "bot-1"}},
    )
    assert channel.responses[-1]["payload"] == {"commands": []}
    fetchers.instance.assert_awaited_once_with("bot-1")
    fetchers.template.assert_awaited_once_with("tpl-1")


@pytest.mark.asyncio
async def test_commands_list_bot_instance_wins_over_injected_identity(monkeypatch, fetchers):
    """metadata 里伪造的 agent_template_id 和 params 注入均不能覆盖 bot 实例行模板。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"data": {"slash_commands": {"compact": []}}}
    channel = _bind()
    await channel.methods["commands.list"](
        object(), "req", {"agent_template_id": "tpl-evil"}, None,
        metadata={
            "routing": {"bot_id": "bot-1"},
            "agent_identity": {"agent_template_id": "tpl-evil"},
        },
    )
    assert [c["name"] for c in channel.responses[-1]["payload"]["commands"]] == ["compact"]
    fetchers.instance.assert_awaited_once_with("bot-1")
    fetchers.template.assert_awaited_once_with("tpl-1")


@pytest.mark.asyncio
async def test_commands_list_without_metadata_fails_closed(monkeypatch, fetchers):
    """metadata 缺失（如 trust=0 且无模板头）：目录为空，不读 params 身份。"""
    _set_edition(monkeypatch, True)
    channel = _bind()
    await channel.methods["commands.list"](
        object(), "req", {"agent_template_id": "tpl-1", "bot_id": "bot-1"}, None,
    )
    assert channel.responses[-1]["payload"] == {"commands": []}
    fetchers.instance.assert_not_awaited()
    fetchers.template.assert_not_awaited()
