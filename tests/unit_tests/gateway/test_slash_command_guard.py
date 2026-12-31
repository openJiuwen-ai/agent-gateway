# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版斜杠命令门禁：身份解析、配置失败关闭、HTTP/WS 一致拒绝。

门禁只在企业版 Web 入口（dispatch_web_request，HTTP/WS 共用）生效；个人版直接
放行且不读配置；TUI/ACP 不经该入口。配置读不到一律按全部未勾选处理。
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.web import invoke as web_invoke
from agent_gateway.channel_manager.web import slash_command_guard as guard
from agent_gateway.enterprise.config.effective import loader as enterprise_loader


def _set_edition(monkeypatch: pytest.MonkeyPatch, enterprise: bool) -> None:
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: enterprise)


@pytest.fixture
def fetchers(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    instance = AsyncMock(return_value=None)
    template = AsyncMock(return_value=None)
    monkeypatch.setattr(enterprise_loader, "fetch_instance_agent_resource", instance)
    monkeypatch.setattr(enterprise_loader, "fetch_agent_template_row", template)
    return SimpleNamespace(instance=instance, template=template)


def _template_row(slash_commands: dict) -> dict:
    return {"template_id": "tpl-1", "data": {"slash_commands": slash_commands}}


# ── 配置读取：bot 实例解析 / 失败关闭 ─────────────────────────


@pytest.mark.asyncio
async def test_config_uses_bot_instance(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"resource_id": "bot-1", "ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": []})
    config = await guard.read_slash_command_config(bot_id="bot-1")
    assert config == {"compact": []}
    fetchers.instance.assert_awaited_once_with("bot-1")
    fetchers.template.assert_awaited_once_with("tpl-1")


@pytest.mark.asyncio
async def test_config_without_identity_returns_none(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    assert await guard.read_slash_command_config(bot_id=None) is None
    fetchers.instance.assert_not_awaited()
    fetchers.template.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instance_row", "template_row"),
    [
        (None, None),
        ({"resource_id": "bot-1"}, None),
        ({"ref_template_id": "tpl-1"}, None),
    ],
)
async def test_config_missing_rows_fail_closed(
    monkeypatch, fetchers, instance_row, template_row
):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = instance_row
    fetchers.template.return_value = template_row
    config = await guard.read_slash_command_config(bot_id="bot-1")
    assert config is None


@pytest.mark.asyncio
async def test_config_fetch_exception_fail_closed(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.side_effect = RuntimeError("db down")
    config = await guard.read_slash_command_config(bot_id="bot-1")
    assert config is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"slash_commands": {"compact": []}}, {"compact": []}),
        (
            {"slash_commands": {"compact": [], "mcp": ["list", "show"]}},
            {"compact": [], "mcp": ["list", "show"]},
        ),
        ('{"slash_commands": {"compact": []}}', {"compact": []}),
        (None, {}),
        ([], {}),
        ({}, {}),
        ({"slash_commands": []}, {}),
        ({"slash_commands": "compact"}, {}),
        ("not json", {}),
        ({"slash_commands": {"compact": "all"}}, {}),
        ({"slash_commands": {"": []}}, {}),
    ],
)
async def test_config_parses_slash_commands_fail_closed(monkeypatch, fetchers, data, expected):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = {"template_id": "tpl-1", "data": data}
    config = await guard.read_slash_command_config(bot_id="bot-1")
    assert config == expected


# ── 门禁：双版本 / 勾选 / 失败关闭 / 方法范围 ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["command.compact", "command.compact.status", "command.mcp"])
async def test_personal_edition_passes_without_config(monkeypatch, fetchers, method):
    _set_edition(monkeypatch, False)
    fetchers.instance.side_effect = AssertionError("personal must not read enterprise config")
    fetchers.template.side_effect = AssertionError("personal must not read enterprise config")
    metadata = {
        "routing": {"bot_id": "bot-1"},
        "agent_identity": {"agent_template_id": "tpl-9"},
    }
    assert await guard.enterprise_slash_command_denial(method=method, metadata=metadata) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["command.compact", "command.compact.status"])
@pytest.mark.parametrize("checked", [False, True])
async def test_enterprise_compact_checked_controls_denial(monkeypatch, fetchers, method, checked):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": []} if checked else {})
    metadata = {"routing": {"bot_id": "bot-1"}}
    denial = await guard.enterprise_slash_command_denial(method=method, metadata=metadata)
    if checked:
        assert denial is None
    else:
        assert denial is not None
        assert denial[1] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_enterprise_config_failure_denies(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.side_effect = RuntimeError("db down")
    denial = await guard.enterprise_slash_command_denial(
        method="command.compact", metadata={"routing": {"bot_id": "bot-1"}}
    )
    assert denial is not None
    assert denial[1] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_enterprise_no_identity_denies(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    denial = await guard.enterprise_slash_command_denial(method="command.compact", metadata={})
    assert denial is not None
    assert denial[1] == "FORBIDDEN"
    fetchers.template.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["commands.list", "chat.send"])
async def test_unguarded_methods_pass_without_config(monkeypatch, fetchers, method):
    _set_edition(monkeypatch, True)
    fetchers.template.side_effect = AssertionError("unguarded methods must not read config")
    assert await guard.enterprise_slash_command_denial(method=method, metadata={}) is None


@pytest.mark.asyncio
async def test_spoofed_agent_template_id_cannot_override_bot_template(monkeypatch, fetchers):
    """伪造 agent_template_id 不能覆盖 bot 实例行解析出的模板（执行与目录均拒绝）。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"resource_id": "bot-1", "ref_template_id": "tpl-limited"}

    async def _template(template_id: str):
        if template_id == "tpl-enabled":
            return _template_row({"compact": [], "mcp": ["list", "show"]})
        if template_id == "tpl-limited":
            return _template_row({})
        return None

    fetchers.template.side_effect = _template
    metadata = {
        "routing": {"bot_id": "bot-1"},
        "agent_identity": {"agent_template_id": "tpl-enabled"},
    }
    denial = await guard.enterprise_slash_command_denial(
        method="command.compact", metadata=metadata
    )
    assert denial is not None
    assert denial[1] == "FORBIDDEN"
    denied_mcp = await guard.enterprise_slash_command_denial(
        method="command.mcp", metadata=metadata, params={"action": "list"}
    )
    assert denied_mcp is not None
    assert denied_mcp[1] == "MCP_FORBIDDEN_ACTION"
    out = await guard.filter_commands_for_enterprise(
        {"commands": [{"name": "compact"}, {"name": "mcp"}]}, metadata
    )
    assert out == {"commands": []}
    assert [call.args for call in fetchers.instance.await_args_list] == [
        ("bot-1",), ("bot-1",), ("bot-1",),
    ]
    assert {call.args for call in fetchers.template.await_args_list} == {("tpl-limited",)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("checked", "action", "allowed"),
    [
        (["list", "show"], "list", True),
        (["list", "show"], "show", True),
        (["list", "show"], "list_tools", True),
        (["list"], "list", True),
        (["list"], "show", False),
        (["list"], "list_tools", False),
        (["show"], "show", True),
        (["show"], "list_tools", True),
        (["show"], "list", False),
        (["show"], " SHOW ", True),
        ([], "list", False),
        (["list", "show"], "add", False),
        (["list", "show"], "update", False),
        (["list", "show"], "inspect_inventory", False),
    ],
)
async def test_enterprise_mcp_action_checked_controls_denial(
    monkeypatch, fetchers, checked, action, allowed
):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"mcp": checked})
    metadata = {"routing": {"bot_id": "bot-1"}}
    denial = await guard.enterprise_slash_command_denial(
        method="command.mcp", metadata=metadata, params={"action": action},
    )
    if allowed:
        assert denial is None
    else:
        assert denial is not None
        assert denial[1] == "MCP_FORBIDDEN_ACTION"


@pytest.mark.asyncio
async def test_enterprise_mcp_unchecked_command_denies(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": []})
    denial = await guard.enterprise_slash_command_denial(
        method="command.mcp",
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"action": "list"},
    )
    assert denial is not None
    assert denial[1] == "MCP_FORBIDDEN_ACTION"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("checked", "action"),
    [
        (["add"], "add"),
        (["list", "add"], "add"),
        (["list", "add"], "update"),
        (["remove"], "remove"),
    ],
)
async def test_enterprise_mcp_write_action_denied_even_if_listed_in_template(
    monkeypatch, fetchers, checked, action
):
    """模板异常配置里出现白名单外参数时，执行门禁仍必须拒绝写操作。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"mcp": checked})
    denial = await guard.enterprise_slash_command_denial(
        method="command.mcp",
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"action": action},
    )
    assert denial is not None
    assert denial[1] == "MCP_FORBIDDEN_ACTION"


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [None, {}, {"action": ""}, {"name": "jira"}])
async def test_enterprise_mcp_default_action_is_list(monkeypatch, fetchers, params):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"mcp": ["list"]})
    denial = await guard.enterprise_slash_command_denial(
        method="command.mcp", metadata={"routing": {"bot_id": "bot-1"}}, params=params,
    )
    assert denial is None


@pytest.mark.asyncio
async def test_enterprise_mcp_default_action_denied_when_only_show(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"mcp": ["show"]})
    denial = await guard.enterprise_slash_command_denial(
        method="command.mcp", metadata={"routing": {"bot_id": "bot-1"}},
    )
    assert denial is not None
    assert denial[1] == "MCP_FORBIDDEN_ACTION"


@pytest.mark.asyncio
async def test_enterprise_mcp_config_failure_denies(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.side_effect = RuntimeError("db down")
    denial = await guard.enterprise_slash_command_denial(
        method="command.mcp",
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"action": "list"},
    )
    assert denial is not None
    assert denial[1] == "MCP_FORBIDDEN_ACTION"


# ── dispatch 集成：HTTP/WS 共用入口、个人版放行、commands.list 身份 ──


@pytest.fixture
def dispatch_channel():
    return SimpleNamespace(
        _method_handlers={},
        _local_only_methods=set(),
        _on_message_cb=AsyncMock(return_value=True),
        send_response=AsyncMock(),
    )


def _patch_dispatch(monkeypatch: pytest.MonkeyPatch, enterprise: bool) -> None:
    _set_edition(monkeypatch, enterprise)
    monkeypatch.setattr(web_invoke, "is_enterprise", lambda: enterprise)
    monkeypatch.setattr(
        web_invoke, "enterprise_skill_upload_denial", AsyncMock(return_value=None)
    )


async def _dispatch(channel, method, message, params=None):
    await web_invoke.dispatch_web_request(
        channel,
        method=method,
        params={} if params is None else params,
        request_id="req-1",
        outbound=object(),
        session_id="sess-1",
        user_message=message,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["command.compact", "command.compact.status"])
async def test_dispatch_denies_unchecked_compact(monkeypatch, fetchers, dispatch_channel, method):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, method, message)
    dispatch_channel.send_response.assert_awaited_once()
    kwargs = dispatch_channel.send_response.await_args.kwargs
    assert kwargs["ok"] is False
    assert kwargs["code"] == "FORBIDDEN"
    dispatch_channel._on_message_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_forwards_checked_compact(monkeypatch, fetchers, dispatch_channel):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": []})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, "command.compact", message)
    dispatch_channel._on_message_cb.assert_awaited_once()
    dispatch_channel.send_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_denies_unchecked_mcp(monkeypatch, fetchers, dispatch_channel):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, "command.mcp", message, {"action": "list"})
    dispatch_channel.send_response.assert_awaited_once()
    kwargs = dispatch_channel.send_response.await_args.kwargs
    assert kwargs["ok"] is False
    assert kwargs["code"] == "MCP_FORBIDDEN_ACTION"
    dispatch_channel._on_message_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_denies_unchecked_mcp_action(monkeypatch, fetchers, dispatch_channel):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"mcp": ["list"]})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, "command.mcp", message, {"action": "show", "name": "jira"})
    dispatch_channel.send_response.assert_awaited_once()
    kwargs = dispatch_channel.send_response.await_args.kwargs
    assert kwargs["ok"] is False
    assert kwargs["code"] == "MCP_FORBIDDEN_ACTION"
    dispatch_channel._on_message_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_forwards_checked_mcp(monkeypatch, fetchers, dispatch_channel):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"mcp": ["list", "show"]})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, "command.mcp", message, {"action": "show", "name": "jira"})
    dispatch_channel._on_message_cb.assert_awaited_once()
    dispatch_channel.send_response.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["command.compact", "command.mcp"])
async def test_dispatch_personal_forwards_without_config(monkeypatch, fetchers, dispatch_channel, method):
    _patch_dispatch(monkeypatch, False)
    fetchers.template.side_effect = AssertionError("personal must not read config")
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, method, message)
    dispatch_channel._on_message_cb.assert_awaited_once()
    dispatch_channel.send_response.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["command.compact", "command.compact.status"])
async def test_http_and_ws_share_identical_denial(monkeypatch, fetchers, method):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    results = []
    for outbound in (SimpleNamespace(kind="ws"), SimpleNamespace(kind="http")):
        channel = SimpleNamespace(
            _method_handlers={},
            _local_only_methods=set(),
            _on_message_cb=AsyncMock(return_value=True),
            send_response=AsyncMock(),
        )
        await web_invoke.dispatch_web_request(
            channel, method=method, params={}, request_id="req-1",
            outbound=outbound, session_id="sess-1", user_message=message,
        )
        call = channel.send_response.await_args
        results.append((call.args[0], call.kwargs["ok"], call.kwargs["code"]))
        channel._on_message_cb.assert_not_awaited()
    assert results[0][1:] == results[1][1:] == (False, "FORBIDDEN")
    assert results[0][0] is not results[1][0]


@pytest.mark.asyncio
async def test_commands_list_receives_trusted_metadata(monkeypatch, fetchers):
    """commands.list 身份走 metadata 注入；params 保持客户端原样、不再合并身份。"""
    _patch_dispatch(monkeypatch, True)
    fetchers.template.return_value = _template_row({})
    handler = AsyncMock()

    async def _invoke(invocation):
        await invocation.handler(
            invocation.ws, invocation.req_id, invocation.params, invocation.session_id,
            metadata=invocation.metadata,
        )

    channel = SimpleNamespace(
        _method_handlers={"commands.list": handler},
        _local_only_methods=set(),
        _on_message_cb=AsyncMock(return_value=False),
        send_response=AsyncMock(),
        invoke_method_handler=_invoke,
    )
    params = {"work_mode": "agent"}
    message = SimpleNamespace(metadata={
        "routing": {"bot_id": "bot-1", "group_id": "g-1"},
        "agent_identity": {"agent_template_id": "tpl-9"},
    })
    await _dispatch(channel, "commands.list", message, params)
    handler.assert_awaited_once()
    assert handler.await_args.args[2] == {"work_mode": "agent"}
    assert handler.await_args.kwargs["metadata"] == message.metadata
    assert params == {"work_mode": "agent"}
    channel.send_response.assert_not_awaited()


@pytest.mark.asyncio
async def test_commands_list_personal_keeps_client_params(monkeypatch, fetchers):
    _patch_dispatch(monkeypatch, False)
    fetchers.template.side_effect = AssertionError("personal must not read config")
    handler = AsyncMock()

    async def _invoke(invocation):
        await invocation.handler(
            invocation.ws, invocation.req_id, invocation.params, invocation.session_id,
            metadata=invocation.metadata,
        )

    channel = SimpleNamespace(
        _method_handlers={"commands.list": handler},
        _local_only_methods=set(),
        _on_message_cb=AsyncMock(return_value=False),
        send_response=AsyncMock(),
        invoke_method_handler=_invoke,
    )
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(channel, "commands.list", message, {"work_mode": "agent"})
    assert handler.await_args.args[2] == {"work_mode": "agent"}
    assert handler.await_args.kwargs["metadata"] == message.metadata


@pytest.mark.asyncio
async def test_commands_list_client_identity_params_not_merged(monkeypatch, fetchers):
    """客户端 params 注入的身份键不被合并进 handler 调用，也不参与过滤。"""
    _patch_dispatch(monkeypatch, True)
    fetchers.template.return_value = _template_row({})
    handler = AsyncMock()

    async def _invoke(invocation):
        await invocation.handler(
            invocation.ws, invocation.req_id, invocation.params, invocation.session_id,
            metadata=invocation.metadata,
        )

    channel = SimpleNamespace(
        _method_handlers={"commands.list": handler},
        _local_only_methods=set(),
        _on_message_cb=AsyncMock(return_value=False),
        send_response=AsyncMock(),
        invoke_method_handler=_invoke,
    )
    params = {"work_mode": "agent", "agent_template_id": "tpl-evil", "bot_id": "bot-evil"}
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(channel, "commands.list", message, params)
    forwarded = handler.await_args.args[2]
    assert forwarded == params
    assert handler.await_args.kwargs["metadata"] == message.metadata


@pytest.mark.asyncio
@pytest.mark.parametrize("checked", [False, True])
async def test_catalog_and_gate_share_one_decision(monkeypatch, fetchers, checked):
    """同一份 metadata：目录可见性与执行门禁放行严格一致。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": []} if checked else {})
    metadata = {"routing": {"bot_id": "bot-1"}}
    denial = await guard.enterprise_slash_command_denial(
        method="command.compact", metadata=metadata
    )
    out = await guard.filter_commands_for_enterprise(
        {"commands": [{"name": "compact"}]}, metadata
    )
    assert (denial is None) == bool(out["commands"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mcp_checked",
    [[], ["bogus"], ["list_tools"], ["add", "update"]],
)
async def test_catalog_omits_mcp_when_no_whitelisted_args_checked(
    monkeypatch, fetchers, mcp_checked
):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": [], "mcp": mcp_checked})
    metadata = {"routing": {"bot_id": "bot-1"}}
    out = await guard.filter_commands_for_enterprise(
        {"commands": [{"name": "compact"}, {"name": "mcp"}]}, metadata
    )
    assert [c["name"] for c in out["commands"]] == ["compact"]
    assert out["commands"][0]["allowed_args"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("checked", [False, True])
async def test_catalog_filters_plan_by_template_check(monkeypatch, fetchers, checked):
    """模板勾选 plan 时目录返回 plan（allowed_args=[]），未勾选时整条过滤掉。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"plan": []} if checked else {})
    metadata = {"routing": {"bot_id": "bot-1"}}
    out = await guard.filter_commands_for_enterprise(
        {"commands": [{"name": "plan"}, {"name": "compact"}]}, metadata
    )
    if checked:
        assert out == {"commands": [{"name": "plan", "allowed_args": []}]}
    else:
        assert out == {"commands": []}


@pytest.mark.asyncio
async def test_fallback_bot_template_requires_match_expr_scope(monkeypatch, fetchers):
    """客户端声明 bot_id 回退模板时，实例行 match_expr 不匹配则失败关闭。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {
        "ref_template_id": "tpl-1",
        "match_expr": "user_id == 'alice'",
    }
    fetchers.template.return_value = _template_row({"compact": [], "mcp": ["list"]})
    denied = await guard.enterprise_slash_command_denial(
        method="command.compact",
        metadata={"user_id": "bob", "routing": {"group_id": "g-1", "bot_id": "bot-1"}},
    )
    assert denied is not None
    assert denied[1] == "FORBIDDEN"
    denied_mcp = await guard.enterprise_slash_command_denial(
        method="command.mcp",
        metadata={"user_id": "bob", "routing": {"group_id": "g-1", "bot_id": "bot-1"}},
        params={"action": "list"},
    )
    assert denied_mcp is not None
    assert denied_mcp[1] == "MCP_FORBIDDEN_ACTION"
    out = await guard.filter_commands_for_enterprise(
        {"commands": [{"name": "compact"}, {"name": "mcp"}]},
        {"user_id": "bob", "routing": {"group_id": "g-1", "bot_id": "bot-1"}},
    )
    assert out == {"commands": []}

    allowed = await guard.enterprise_slash_command_denial(
        method="command.compact",
        metadata={"user_id": "alice", "routing": {"group_id": "g-1", "bot_id": "bot-1"}},
    )
    assert allowed is None


@pytest.mark.asyncio
async def test_fallback_bot_template_rejects_invalid_match_expr_and_group(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {
        "ref_template_id": "tpl-1",
        "match_expr": "not a valid expr !!!",
    }
    fetchers.template.return_value = _template_row({"compact": []})
    metadata = {"user_id": "alice", "routing": {"group_id": "g-1", "bot_id": "bot-1"}}
    assert await guard.enterprise_slash_command_denial(
        method="command.compact", metadata=metadata
    ) is not None

    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    metadata_with_groups = {
        "user_id": "alice",
        "user_groups": {"g-1": "G1"},
        "routing": {"group_id": "g-evil", "bot_id": "bot-1"},
    }
    assert await guard.enterprise_slash_command_denial(
        method="command.compact", metadata=metadata_with_groups
    ) is not None
    assert await guard.enterprise_slash_command_denial(
        method="command.compact",
        metadata={**metadata_with_groups, "routing": {"group_id": "g-1", "bot_id": "bot-1"}},
    ) is None


@pytest.mark.asyncio
async def test_config_bot_fallback_without_identity_fails_closed(monkeypatch, fetchers):
    """bot_id 回退实例行时即使调用方未给身份也按空身份核对 match_expr，失败关闭。"""
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {
        "ref_template_id": "tpl-1",
        "match_expr": "user_id == 'alice'",
    }
    fetchers.template.return_value = _template_row({"compact": []})
    assert await guard.read_slash_command_config(bot_id="bot-1") is None
    assert (
        await guard.read_slash_command_config(
            bot_id="bot-1",
            match_identity={"user_id": "alice", "bot_id": "bot-1"},
        )
        == {"compact": []}
    )


# ── plan 模式执行门禁：chat.send / session.create 按自身 mode 判定 ──


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["chat.send", "session.create"])
@pytest.mark.parametrize("checked", [False, True])
async def test_enterprise_plan_mode_checked_controls_denial(
    monkeypatch, fetchers, method, checked
):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"plan": []} if checked else {})
    denial = await guard.enterprise_slash_command_denial(
        method=method,
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"mode": "agent.work.plan"},
    )
    if checked:
        assert denial is None
    else:
        assert denial is not None
        assert denial[1] == "FORBIDDEN"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "agent.plan",
        "code.plan",
        "agent.work.plan",
        "agent.code.plan",
        "team.plan",
        "team.plan.normal",
        "team.plan.code",
        "team.work.plan",
        "team.code.plan",
        "ptc.work.plan",
        "AGENT.WORK.PLAN",
    ],
)
async def test_enterprise_plan_denies_all_plan_wire_modes(monkeypatch, fetchers, mode):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({})
    denial = await guard.enterprise_slash_command_denial(
        method="chat.send",
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"mode": mode},
    )
    assert denial is not None
    assert denial[1] == "FORBIDDEN"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["chat.send", "session.create"])
@pytest.mark.parametrize("mode", ["agent.work.normal", "team.work.normal", "team.code.normal", "", None])
async def test_enterprise_non_plan_mode_passes_without_config_read(
    monkeypatch, fetchers, method, mode
):
    _set_edition(monkeypatch, True)
    fetchers.instance.side_effect = AssertionError("non-plan must not read config")
    fetchers.template.side_effect = AssertionError("non-plan must not read config")
    denial = await guard.enterprise_slash_command_denial(
        method=method,
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"mode": mode},
    )
    assert denial is None


@pytest.mark.asyncio
async def test_enterprise_chat_send_without_plan_param_passes_without_config_read(
    monkeypatch, fetchers
):
    _set_edition(monkeypatch, True)
    fetchers.instance.side_effect = AssertionError("non-plan must not read config")
    fetchers.template.side_effect = AssertionError("non-plan must not read config")
    assert await guard.enterprise_slash_command_denial(
        method="chat.send",
        metadata={"routing": {"bot_id": "bot-1"}},
    ) is None


@pytest.mark.asyncio
async def test_enterprise_plan_config_failure_denies(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.side_effect = RuntimeError("db down")
    denial = await guard.enterprise_slash_command_denial(
        method="chat.send",
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"mode": "agent.work.plan"},
    )
    assert denial is not None
    assert denial[1] == "FORBIDDEN"


@pytest.mark.asyncio
async def test_personal_edition_plan_chat_send_passes_without_config(monkeypatch, fetchers):
    _set_edition(monkeypatch, False)
    fetchers.instance.side_effect = AssertionError("personal must not read config")
    fetchers.template.side_effect = AssertionError("personal must not read config")
    denial = await guard.enterprise_slash_command_denial(
        method="chat.send",
        metadata={"routing": {"bot_id": "bot-1"}},
        params={"mode": "agent.work.plan"},
    )
    assert denial is None


@pytest.mark.asyncio
@pytest.mark.parametrize("checked", [False, True])
async def test_plan_catalog_and_gate_share_one_decision(monkeypatch, fetchers, checked):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"plan": []} if checked else {})
    metadata = {"routing": {"bot_id": "bot-1"}}
    denial = await guard.enterprise_slash_command_denial(
        method="chat.send",
        metadata=metadata,
        params={"mode": "team.work.plan"},
    )
    out = await guard.filter_commands_for_enterprise(
        {"commands": [{"name": "plan"}]}, metadata
    )
    assert (denial is None) == bool(out["commands"])


@pytest.mark.asyncio
async def test_dispatch_denies_unchecked_plan_mode_chat_send(
    monkeypatch, fetchers, dispatch_channel
):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(
        dispatch_channel,
        "chat.send",
        message,
        {"mode": "agent.work.plan", "content": "hi"},
    )
    dispatch_channel.send_response.assert_awaited_once()
    kwargs = dispatch_channel.send_response.await_args.kwargs
    assert kwargs["ok"] is False
    assert kwargs["code"] == "FORBIDDEN"
    dispatch_channel._on_message_cb.assert_not_awaited()


@pytest.mark.asyncio
async def test_dispatch_forwards_checked_plan_mode_chat_send(
    monkeypatch, fetchers, dispatch_channel
):
    _patch_dispatch(monkeypatch, True)
    fetchers.instance.return_value = {"ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"plan": []})
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(
        dispatch_channel,
        "chat.send",
        message,
        {"mode": "agent.work.plan", "content": "hi"},
    )
    dispatch_channel._on_message_cb.assert_awaited_once()
    dispatch_channel.send_response.assert_not_awaited()
