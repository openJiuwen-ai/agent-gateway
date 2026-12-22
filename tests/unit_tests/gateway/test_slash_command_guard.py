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


# ── 配置读取：身份优先 / 回退 / 失败关闭 ─────────────────────


@pytest.mark.asyncio
async def test_config_prefers_agent_template_id(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.template.return_value = _template_row({"compact": []})
    fetchers.instance.side_effect = AssertionError("template id must skip instance lookup")
    config = await guard.read_slash_command_config(agent_template_id="tpl-9", bot_id="bot-1")
    assert config == {"compact": []}
    fetchers.template.assert_awaited_once_with("tpl-9")


@pytest.mark.asyncio
async def test_config_falls_back_to_bot_instance(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = {"resource_id": "bot-1", "ref_template_id": "tpl-1"}
    fetchers.template.return_value = _template_row({"compact": []})
    config = await guard.read_slash_command_config(agent_template_id=None, bot_id="bot-1")
    assert config == {"compact": []}
    fetchers.instance.assert_awaited_once_with("bot-1")
    fetchers.template.assert_awaited_once_with("tpl-1")


@pytest.mark.asyncio
async def test_config_without_identity_returns_none(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    assert await guard.read_slash_command_config(agent_template_id=None, bot_id=None) is None
    fetchers.instance.assert_not_awaited()
    fetchers.template.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("instance_row", "template_row", "template_id"),
    [
        (None, None, None),
        ({"resource_id": "bot-1"}, None, None),
        ({"ref_template_id": "tpl-1"}, None, None),
        (None, None, "tpl-9"),
    ],
)
async def test_config_missing_rows_fail_closed(
    monkeypatch, fetchers, instance_row, template_row, template_id
):
    _set_edition(monkeypatch, True)
    fetchers.instance.return_value = instance_row
    fetchers.template.return_value = template_row
    config = await guard.read_slash_command_config(
        agent_template_id=template_id, bot_id="bot-1"
    )
    assert config is None


@pytest.mark.asyncio
async def test_config_fetch_exception_fail_closed(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.template.side_effect = RuntimeError("db down")
    config = await guard.read_slash_command_config(agent_template_id="tpl-9", bot_id=None)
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
    fetchers.template.return_value = {"template_id": "tpl-1", "data": data}
    config = await guard.read_slash_command_config(agent_template_id="tpl-1", bot_id=None)
    assert config == expected


# ── 门禁：双版本 / 勾选 / 失败关闭 / 方法范围 ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["command.compact", "command.compact.status"])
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
@pytest.mark.parametrize("method", ["command.mcp", "commands.list", "chat.send"])
async def test_unguarded_methods_pass_without_config(monkeypatch, fetchers, method):
    _set_edition(monkeypatch, True)
    fetchers.template.side_effect = AssertionError("batch 1 must not read config here")
    assert await guard.enterprise_slash_command_denial(method=method, metadata={}) is None


@pytest.mark.asyncio
async def test_denial_prefers_template_identity(monkeypatch, fetchers):
    _set_edition(monkeypatch, True)
    fetchers.template.return_value = _template_row({"compact": []})
    fetchers.instance.side_effect = AssertionError("template identity must skip instance lookup")
    metadata = {
        "routing": {"bot_id": "bot-1"},
        "agent_identity": {"agent_template_id": "tpl-9"},
    }
    denial = await guard.enterprise_slash_command_denial(method="command.compact", metadata=metadata)
    assert denial is None
    fetchers.template.assert_awaited_once_with("tpl-9")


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
async def test_dispatch_personal_forwards_without_config(monkeypatch, fetchers, dispatch_channel):
    _patch_dispatch(monkeypatch, False)
    fetchers.template.side_effect = AssertionError("personal must not read config")
    message = SimpleNamespace(metadata={"routing": {"bot_id": "bot-1"}})
    await _dispatch(dispatch_channel, "command.compact", message)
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
