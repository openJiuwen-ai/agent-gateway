# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from agent_gateway.application.channel_mount import (
    ChannelMountPlan,
    MountPrecondition,
    bind_channel_runtime,
)
from agent_gateway.channel_manager.base import ChannelType


def _channel() -> SimpleNamespace:
    return SimpleNamespace(set_handshake_auth=Mock(), container_file_client=None)


def _manager() -> SimpleNamespace:
    web = _channel()
    tui = _channel()
    subscribe = Mock()
    manager = SimpleNamespace(
        get_channel=lambda kind: {
            ChannelType.WEB: web,
            ChannelType.CLI: tui,
        }.get(kind),
        subscribe_channel_events=subscribe,
    )
    return SimpleNamespace(manager=manager, web=web, tui=tui, subscribe=subscribe)


def test_new_client_receives_snapshot_rules_and_subscription_without_legacy_setter() -> None:
    state = _manager()
    authenticate = Mock()
    bind = Mock()
    legacy = Mock()
    client = SimpleNamespace(
        authenticate_http=authenticate,
        bind_channel_runtime=bind,
        set_channel_manager=legacy,
    )

    bind_channel_runtime(client, state.manager)

    state.web.set_handshake_auth.assert_called_once_with(authenticate)
    state.tui.set_handshake_auth.assert_called_once_with(authenticate)
    legacy.assert_not_called()
    assert bind.call_args.kwargs["subscribe_events"] is state.subscribe
    select_snapshot = bind.call_args.kwargs["select_snapshot"]
    merge_snapshot = bind.call_args.kwargs["merge_snapshot"]
    assert select_snapshot(
        {"feishu": {"apps": []}, "discord": {"bot_token": "drop"}}
    ) == {"feishu": {"apps": []}}
    assert merge_snapshot(
        {"feishu": {"apps": [{"app_id": "old"}]}},
        {"feishu": {"apps": []}},
    ) == {"feishu": {"apps": []}}


def test_new_client_can_attach_web_channel_capabilities() -> None:
    state = _manager()
    attach_web = Mock()
    client = SimpleNamespace(
        authenticate_http=Mock(),
        bind_channel_runtime=Mock(),
        attach_web_channel=attach_web,
    )

    bind_channel_runtime(client, state.manager)

    attach_web.assert_called_once_with(state.web)


def test_legacy_client_keeps_its_existing_binding_path() -> None:
    state = _manager()
    legacy = Mock()
    client = SimpleNamespace(set_channel_manager=legacy)

    bind_channel_runtime(client, state.manager)

    legacy.assert_called_once_with(state.manager)
    state.web.set_handshake_auth.assert_not_called()
    state.tui.set_handshake_auth.assert_not_called()


def test_client_without_channel_binding_is_unchanged() -> None:
    state = _manager()

    bind_channel_runtime(SimpleNamespace(), state.manager)

    state.web.set_handshake_auth.assert_not_called()
    state.tui.set_handshake_auth.assert_not_called()
    state.subscribe.assert_not_called()


async def test_channel_mount_uses_the_application_binding_boundary() -> None:
    state = _manager()
    bind = Mock()
    client = SimpleNamespace(
        authenticate_http=Mock(),
        bind_channel_runtime=bind,
    )
    plan = ChannelMountPlan(
        owner=SimpleNamespace(),
        services=SimpleNamespace(
            client=client,
            channel_manager=state.manager,
        ),
        log_stage=Mock(),
    )

    await plan._ensure_preconditions((MountPrecondition.CLIENT_SUBSCRIBED,))

    bind.assert_called_once()
    assert bind.call_args.kwargs["subscribe_events"] is state.subscribe


def test_managed_router_only_imports_channel_type_from_channel_manager() -> None:
    source_path = (
        Path(__file__).resolve().parents[3]
        / "agent_gateway"
        / "southbound"
        / "orchestration"
        / "managed"
        / "router.py"
    )
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.extend(f"{node.module}.{alias.name}" for alias in node.names)

    channel_imports = [
        name
        for name in imported
        if name == "agent_gateway.channel_manager" or name.startswith("agent_gateway.channel_manager.")
    ]
    assert channel_imports == ["agent_gateway.channel_manager.base.ChannelType"]
