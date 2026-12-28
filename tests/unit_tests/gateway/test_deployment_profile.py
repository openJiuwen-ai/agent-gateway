# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Static deployment profile facts and startup fail-fast validation boundary."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest


@pytest.mark.parametrize(
    ("edition", "runtime_profile", "mode", "configured_type", "expected"),
    [
        ("Enterprise", "AgentOS", "", " ADX_ROUTER ", ("enterprise", "agentos", "", "adx_router")),
        ("personal", "", "", None, ("personal", "", "", "websocket")),
    ],
)
def test_resolve_deployment_profile_reads_static_facts(
    monkeypatch: pytest.MonkeyPatch,
    edition: str,
    runtime_profile: str,
    mode: str,
    configured_type: str | None,
    expected: tuple[str, str, str, str],
) -> None:
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", runtime_profile)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", mode)
    config = {"gateway": {"agent_client": {"type": configured_type}}} if configured_type else {}
    profile = resolve_deployment_profile(config)

    assert (
        profile.edition,
        profile.runtime_profile,
        profile.client_mode,
        profile.agent_client_type,
    ) == expected
    assert profile.is_enterprise is (expected[0] == "enterprise")
    assert profile.is_agentos_runtime is (expected[1] == "agentos")
    assert profile.is_router_client is (expected[3] in {"agentos_router", "adx_router"})
    assert profile.user_plane_enabled is False


def test_deployment_profile_is_frozen_and_exposes_derived_facts() -> None:
    from agent_gateway.startup.deployment_profile import DeploymentProfile

    profile = DeploymentProfile("enterprise", "agentos", "runtime", "websocket")
    assert profile.is_enterprise is True
    assert profile.is_agentos_runtime is True
    assert profile.user_plane_enabled is True
    with pytest.raises(FrozenInstanceError):
        profile.edition = "personal"


def test_resolve_deployment_profile_rejects_personal_runtime_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.southbound.clients.mode import AgentClientModeError
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    with pytest.raises(AgentClientModeError, match="仅支持企业版"):
        resolve_deployment_profile({})


def test_resolve_deployment_profile_rejects_runtime_router_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.southbound.clients.mode import AgentClientModeError
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    config = {"gateway": {"agent_client": {"type": "agentos_router"}}}
    with pytest.raises(AgentClientModeError, match="type=agentos_router"):
        resolve_deployment_profile(config)


def test_resolve_deployment_profile_validates_user_plane_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.enterprise.user_plane_auth.enabled import (
        UserPlaneConfigurationError,
    )
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    for name in (
        "GATEWAY_IDENTITY_CENTER_URL",
        "GATEWAY_MANAGER_DB_TYPE",
        "GATEWAY_MANAGER_DB_SQLITE_PATH",
        "GATEWAY_MANAGER_DB_HOST",
        "GATEWAY_MANAGER_DB_PORT",
        "GATEWAY_MANAGER_DB_USER",
        "GATEWAY_MANAGER_DB_PASSWORD",
        "GATEWAY_MANAGER_DB_NAME",
    ):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(UserPlaneConfigurationError, match="GATEWAY_IDENTITY_CENTER_URL"):
        resolve_deployment_profile({"gateway": {"agent_client": {"type": "websocket"}}})


def test_resolve_deployment_profile_validates_etcd_tls_before_client_selection(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    from agent_gateway.common.security.link_tls import LinkTLSError
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    monkeypatch.setenv("AGENT_GATEWAY_ETCD_TLS_CA_FILE", str(tmp_path / "missing-ca.pem"))
    config = {
        "gateway": {
            "agent_client": {"type": "agentos_router"},
            "cron": {"etcd_endpoints": ["https://127.0.0.1:2379"]},
        },
    }
    with pytest.raises(LinkTLSError, match="missing-ca.pem"):
        resolve_deployment_profile(config)


async def test_single_resolves_deployment_profile_before_assembling_services(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.application import single
    from agent_gateway.common import config as config_module

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "")
    for name in (
        "AGENT_GATEWAY_WEB_TLS_CERT_FILE",
        "AGENT_GATEWAY_WEB_TLS_KEY_FILE",
        "AGENT_GATEWAY_WEB_TLS_CA_FILE",
        "AGENT_GATEWAY_WEB_TLS_CLIENT_AUTH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        config_module,
        "get_config",
        lambda: {"gateway": {"agent_client": {"type": "adx_router"}}},
    )
    assemble = AsyncMock(side_effect=RuntimeError("stop after profile"))
    monkeypatch.setattr(single, "assemble_services", assemble)

    from agent_gateway.startup.startup_context import StartupContext
    ctx = StartupContext(
        agent_server_url="ws://example/ws", web_host="127.0.0.1", web_port=0, web_path="/ws",
        shutdown_event=Mock(), config_saved_factory=Mock(), restart_gateway=Mock(),
        process_start_t0=0.0, startup_import_phases=[], preprocessor=Mock(),
        connect_with_retry=AsyncMock(),
    )
    with pytest.raises(RuntimeError, match="stop after profile"):
        await single.run_single(ctx)

    profile = assemble.await_args.args[0]
    assert (
        profile.edition,
        profile.runtime_profile,
        profile.agent_client_type,
    ) == ("enterprise", "agentos", "adx_router")
    assert assemble.await_args.args[1] is ctx


def test_register_edition_req_methods_uses_explicit_enterprise_fact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.common import protocol_methods

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    registered = Mock()
    monkeypatch.setattr(protocol_methods, "ensure_team_control_req_methods", registered)

    protocol_methods.register_edition_req_methods(enterprise=False)
    registered.assert_not_called()
    protocol_methods.register_edition_req_methods(enterprise=True)
    registered.assert_called_once_with()


@pytest.mark.parametrize(("edition", "shared"), [("personal", True), ("enterprise", False)])
def test_finalize_deployment_profile_fills_fixed_client_capabilities(
    monkeypatch: pytest.MonkeyPatch, edition: str, shared: bool,
) -> None:
    from agent_gateway.startup.deployment_profile import (
        finalize_deployment_profile,
        resolve_deployment_profile,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "")
    static_profile = resolve_deployment_profile({})
    profile = finalize_deployment_profile(static_profile, extension=None)

    assert profile is not static_profile
    assert profile.managed_routing is False
    assert profile.shared_directory_layout is shared
    assert profile.requires_initial_connection is True
    assert profile.agent_client_mode == "websocket"


def test_finalize_deployment_profile_reads_extension_client_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.startup.deployment_profile import (
        finalize_deployment_profile,
        resolve_deployment_profile,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "")
    client = Mock(
        agent_client_mode="adx_router",
        managed_routing=True,
        shared_directory_layout=True,
        requires_initial_connection=False,
    )
    extension = Mock(metadata=Mock(id="adx_router", name="adx"), get_client=Mock(return_value=client))
    config = {"gateway": {"agent_client": {"type": "adx_router"}}}
    profile = finalize_deployment_profile(resolve_deployment_profile(config), extension=extension)

    assert profile.managed_routing is True
    assert profile.shared_directory_layout is True
    assert profile.requires_initial_connection is False
    assert profile.agent_client_mode == "adx_router"


@pytest.mark.parametrize("edition", ["personal", "enterprise"])
@pytest.mark.parametrize("shared_directory_layout", [False, True])
def test_finalize_deployment_profile_preserves_static_extension_layout(
    monkeypatch: pytest.MonkeyPatch, edition: str, shared_directory_layout: bool,
) -> None:
    from agent_gateway.southbound.clients.static.client import build_static_client
    from agent_gateway.startup.deployment_profile import (
        finalize_deployment_profile,
        resolve_deployment_profile,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", edition)
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "")
    client = build_static_client("ws://agent:18092", shared_directory_layout=shared_directory_layout)
    extension = SimpleNamespace(
        metadata=SimpleNamespace(id="external", name="external"),
        get_client=lambda: client,
    )
    profile = finalize_deployment_profile(resolve_deployment_profile({}), extension=extension)

    assert profile.shared_directory_layout is shared_directory_layout
    assert profile.requires_initial_connection is True
    assert profile.agent_client_mode == "websocket"


def test_finalize_deployment_profile_rejects_unregistered_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.startup.deployment_profile import (
        finalize_deployment_profile,
        resolve_deployment_profile,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "")
    config = {"gateway": {"agent_client": {"type": "agentos_router"}}}
    static_profile = resolve_deployment_profile(config)
    extension = SimpleNamespace(
        metadata=SimpleNamespace(id="adx_router", name="adx"),
        get_client=lambda: object(),
    )
    with pytest.raises(RuntimeError, match="not registered"):
        finalize_deployment_profile(static_profile, extension=extension)


def test_finalize_deployment_profile_reads_runtime_extension_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_gateway.startup.deployment_profile import (
        finalize_deployment_profile,
        resolve_deployment_profile,
    )

    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://identity.example")
    monkeypatch.setenv("GATEWAY_MANAGER_DB_TYPE", "sqlite")
    monkeypatch.setenv("GATEWAY_MANAGER_DB_SQLITE_PATH", ":memory:")
    client = SimpleNamespace(agent_client_mode="runtime", requires_initial_connection=False)
    extension = SimpleNamespace(
        metadata=SimpleNamespace(id="openjiuwen_runtime_management", name="runtime"),
        get_client=lambda: client,
    )
    profile = finalize_deployment_profile(
        resolve_deployment_profile({"gateway": {"agent_client": {"type": "websocket"}}}),
        extension=extension,
    )

    assert profile.client_mode == "runtime"
    assert profile.agent_client_mode == "runtime"
    assert profile.managed_routing is False
    assert profile.shared_directory_layout is False
    assert profile.requires_initial_connection is False
