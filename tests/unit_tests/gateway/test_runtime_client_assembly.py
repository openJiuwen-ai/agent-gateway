# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Southbound client assembly errors must survive optional extension loading."""
import asyncio
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.southbound.orchestration.assembly import resolve_agent_server_client
from agent_gateway.southbound.orchestration.mode import (
    ROUTER_CLIENT_TYPES,
    AgentClientModeError,
    is_runtime_agent_client,
    validate_agent_client_configuration,
)
from agent_gateway.extensions.manager import ExtensionManager
from agent_gateway.extensions.registry import ExtensionRegistry


def _profile(*, enterprise: bool = False, client_mode: str = ""):
    from agent_gateway.startup.deployment_profile import DeploymentProfile

    return DeploymentProfile(
        edition="enterprise" if enterprise else "personal",
        runtime_profile="",
        client_mode=client_mode,
        agent_client_type="websocket",
        managed_routing=False,
        shared_directory_layout=not enterprise,
        requires_initial_connection=True,
        agent_client_mode="websocket",
    )


@pytest.mark.parametrize(("legacy", "implementation"), [
    ("agent_client_mode", "southbound.orchestration.mode"),
    ("common.client.agent_client", "southbound.client"),
    ("southbound.orchestration.client", "southbound.orchestration.assembly"),
    ("extensions.agentos.agentos_router.router_client", "southbound.orchestration.managed.router"),
    ("extensions.agentos.agentos_router.agent_manager", "southbound.orchestration.managed.agent_manager"),
])
def test_legacy_client_imports_share_the_implementation_module(legacy: str, implementation: str) -> None:
    """Patches through a legacy path must reach the module used by the client."""
    assert import_module(f"agent_gateway.{legacy}") is import_module(f"agent_gateway.{implementation}")


@pytest.mark.parametrize("selected", ["agentos_router", "adx_router"])
def test_runtime_conflicting_configuration_fails(selected, monkeypatch):
    # runtime 只允许企业版，先满足该前提，再验证 router 类型冲突。
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with pytest.raises(AgentClientModeError, match=f"type={selected}"):
        validate_agent_client_configuration(
            {"gateway": {"agent_client": {"type": selected}}}, mode="runtime",
        )


@pytest.mark.parametrize("selected", ["agentos_router", "adx_router"])
def test_router_client_types_cover_both_router_extensions(selected):
    """冲突校验与 SSH 渠道准入共用 ROUTER_CLIENT_TYPES，避免两处口径漂移。"""
    assert selected in ROUTER_CLIENT_TYPES


@pytest.mark.parametrize("configured", ["AGENTOS_ROUTER", " adx_router "])
def test_runtime_conflict_check_normalizes_configured_type(configured, monkeypatch):
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    with pytest.raises(AgentClientModeError):
        validate_agent_client_configuration(
            {"gateway": {"agent_client": {"type": configured}}}, mode="runtime",
        )


@pytest.mark.parametrize("mode", ["", "websocket", "unknown"])
@pytest.mark.parametrize("selected", ["agentos_router", "adx_router", "websocket"])
def test_existing_router_configuration_is_unchanged(mode, selected):
    validate_agent_client_configuration(
        {"gateway": {"agent_client": {"type": selected}}}, mode=mode,
    )
    client = object()
    assert resolve_agent_server_client(
        SimpleNamespace(get_client=lambda: client), mode=mode,
        websocket_factory=lambda: pytest.fail("registered extension must win"),
    ) is client


def test_a_class_name_is_not_a_runtime_capability():
    client_type = type("RuntimeRoutedAgentClient", (), {})
    assert not is_runtime_agent_client(client_type())
    with pytest.raises(AgentClientModeError):
        resolve_agent_server_client(
            SimpleNamespace(get_client=client_type), mode="runtime",
            websocket_factory=lambda: pytest.fail("must not fall back"),
        )


@pytest.mark.parametrize("enterprise", [False, True])
def test_fixed_assembly_declares_deployment_capabilities(enterprise):
    from agent_gateway.routing.e2a_proxy import is_agentos_routing_client, is_legacy_shared_directory_client
    from agent_gateway.southbound.orchestration.assembly import assemble_client
    from agent_gateway.southbound.orchestration.static.client import StaticAgentClient

    client = assemble_client(
        None, profile=_profile(enterprise=enterprise, client_mode="websocket"), uri="ws://agent:18092",
        restart_agentserver=AsyncMock(),
    )
    assert isinstance(client, StaticAgentClient)
    assert (client.lifecycle_status() is None) is enterprise
    assert client.requires_initial_connection is True
    assert is_legacy_shared_directory_client(client) is not enterprise
    assert not is_agentos_routing_client(client)


def test_static_profile_fixed_assembly_uses_default_shared_layout(monkeypatch):
    from agent_gateway.southbound.orchestration.assembly import assemble_client
    from agent_gateway.startup.deployment_profile import resolve_deployment_profile

    monkeypatch.setenv("JIUWENSWARM_EDITION", "personal")
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "")
    profile = resolve_deployment_profile({})
    client = assemble_client(None, profile=profile, uri="ws://agent:18092")
    assert profile.shared_directory_layout is False
    assert client.shared_directory_layout is True


@pytest.mark.parametrize("enterprise", [False, True])
@pytest.mark.parametrize("shared_directory_layout", [False, True])
def test_extension_static_client_preserves_declared_layout(enterprise, shared_directory_layout):
    from agent_gateway.southbound.orchestration.assembly import assemble_client
    from agent_gateway.southbound.orchestration.static.client import build_static_client

    uri = "ws://agent:18092"
    client = build_static_client(uri, shared_directory_layout=shared_directory_layout)
    extension = SimpleNamespace(get_client=lambda: client)
    assembled = assemble_client(
        extension, profile=_profile(enterprise=enterprise, client_mode="websocket"), uri=uri,
    )

    assert assembled is client
    assert assembled.requires_initial_connection is True
    assert assembled.shared_directory_layout is shared_directory_layout


@pytest.mark.parametrize("enterprise", [False, True])
def test_extension_static_client_defaults_to_remote_layout(enterprise):
    from agent_gateway.southbound.orchestration.static.client import build_static_client
    from agent_gateway.southbound.orchestration.assembly import assemble_client

    uri = "ws://agent:18092"
    client = build_static_client(uri)
    extension = SimpleNamespace(get_client=lambda: client)
    assembled = assemble_client(
        extension, profile=_profile(enterprise=enterprise, client_mode="websocket"), uri=uri,
    )

    assert assembled is client
    assert assembled.requires_initial_connection is True
    assert assembled.shared_directory_layout is False


@pytest.mark.parametrize("platform", ["agentos_router", "adx_router", "runtime"])
def test_dynamic_assembly_reuses_the_extension_client(platform):
    from agent_gateway.extensions.adx.router_client import AdxRouterClient
    from agent_gateway.routing.e2a_proxy import is_agentos_routing_client, is_legacy_shared_directory_client
    from agent_gateway.southbound.orchestration.assembly import assemble_client
    from agent_gateway.southbound.client import SouthboundAgentClient
    from agent_gateway.extensions.runtime_management_extension.runtime_routed_client import RuntimeRoutedAgentClient
    from agent_gateway.southbound.orchestration.managed.client import AgentOSRouterClient

    client_type = {
        "agentos_router": AgentOSRouterClient,
        "adx_router": AdxRouterClient,
        "runtime": RuntimeRoutedAgentClient,
    }[platform]
    client = object.__new__(client_type)
    extension = SimpleNamespace(get_client=lambda: client)
    assembled = assemble_client(
        extension,
        profile=_profile(enterprise=True, client_mode="runtime" if platform == "runtime" else ""),
        uri="ws://unused",
    )
    assert assembled is client
    assert isinstance(assembled, SouthboundAgentClient)
    assert assembled.agent_client_mode == platform
    assert assembled.requires_initial_connection is False
    assert not is_legacy_shared_directory_client(assembled)
    assert is_agentos_routing_client(assembled) is (platform != "runtime")


@pytest.mark.parametrize("first,second", [
    ("runtime", "agentos_router"), ("adx_router", "runtime"),
    ("agentos_router", "adx_router"), ("runtime", "runtime"),
])
def test_registry_rejects_second_registration_without_overwriting(first, second):
    registry = ExtensionRegistry(callback_framework=Mock(), config={}, logger=Mock())
    original = SimpleNamespace(metadata=SimpleNamespace(id=first))
    registry.register_agent_server_client(original)
    with pytest.raises(AgentClientModeError, match="already registered"):
        registry.register_agent_server_client(SimpleNamespace(metadata=SimpleNamespace(id=second)))
    assert registry.get_agent_server_client_extension() is original


def test_registry_accepts_same_instance_registration_twice():
    """同一实例重复注册保持幂等（多扩展根/复用 registry 的进程）。"""
    registry = ExtensionRegistry(callback_framework=Mock(), config={}, logger=Mock())
    original = SimpleNamespace(metadata=SimpleNamespace(id="runtime"))
    registry.register_agent_server_client(original)
    registry.register_agent_server_client(original)
    assert registry.get_agent_server_client_extension() is original


@pytest.mark.asyncio
async def test_manager_does_not_swallow_client_assembly_error(monkeypatch):
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {})
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._loaded_extensions = []
    manager.loader = SimpleNamespace(
        discover_extension_roots=lambda: [Path("runtime")],
        load_manifest=lambda path: {},
        load_extension=AsyncMock(side_effect=AgentClientModeError("duplicate client")),
    )
    with pytest.raises(AgentClientModeError, match="duplicate client"):
        await manager.load_all_extensions()


@pytest.mark.asyncio
async def test_optional_extension_failure_retains_legacy_behavior(monkeypatch):
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {})
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._loaded_extensions = []
    manager.loader = SimpleNamespace(
        discover_extension_roots=lambda: [Path("optional")],
        load_manifest=lambda path: {},
        load_extension=AsyncMock(side_effect=ImportError("optional missing")),
    )
    await manager.load_all_extensions()
    assert manager._loaded_extensions == []


@pytest.mark.asyncio
async def test_selected_runtime_import_failure_is_fatal(monkeypatch):
    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    monkeypatch.setattr("agent_gateway.extensions.manager.get_config", lambda: {})
    manager = ExtensionManager.__new__(ExtensionManager)
    manager._loaded_extensions = []
    error = ImportError("runtime dependency missing")
    manager.loader = SimpleNamespace(
        discover_extension_roots=lambda: [Path("runtime_management_extension")],
        load_manifest=lambda path: {"id": "openjiuwen_runtime_management"},
        load_extension=AsyncMock(side_effect=error),
    )
    with pytest.raises(AgentClientModeError, match="runtime extension failed") as exc:
        await manager.load_all_extensions()
    assert exc.value.__cause__ is error


@pytest.mark.asyncio
async def test_app_runtime_load_failure_never_constructs_websocket(monkeypatch):
    from agent_gateway import app_gateway
    from agent_gateway.application import services
    from agent_gateway.southbound.orchestration.static import client as static_client

    monkeypatch.setenv("GATEWAY_AGENT_CLIENT_MODE", "runtime")
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")
    # 企业版 runtime 模式即用户面场景，启动校验要求身份中心和 Manager 库的配置齐全。
    monkeypatch.setenv("GATEWAY_IDENTITY_CENTER_URL", "https://identity.example")
    monkeypatch.setenv("GATEWAY_MANAGER_DB_TYPE", "sqlite")
    monkeypatch.setenv("GATEWAY_MANAGER_DB_SQLITE_PATH", ":memory:")
    monkeypatch.setattr("agent_gateway.extensions.redis.init_gateway_redis_from_config", AsyncMock())
    monkeypatch.setattr("agent_gateway.storage_assembly.setup.start_gateway_storage", AsyncMock())
    monkeypatch.setattr("agent_gateway.common.config.get_config", lambda: {})
    registry = SimpleNamespace(get_agent_server_client_extension=lambda: None)
    monkeypatch.setattr(ExtensionRegistry, "create_instance", lambda **kwargs: registry)
    monkeypatch.setattr(ExtensionManager, "_setup_search_paths", lambda self: None)
    monkeypatch.setattr(ExtensionManager, "load_all_extensions", AsyncMock())
    monkeypatch.setattr(ExtensionManager, "list_extensions", lambda self: [])
    monkeypatch.setattr(services, "configure_gateway_telemetry", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        static_client, "build_static_client",
        lambda *args, **kwargs: pytest.fail("explicit runtime must not construct a fixed client"),
    )
    with pytest.raises(AgentClientModeError, match="未加载"):
        await app_gateway._run("ws://unused", "127.0.0.1", 0, "/ws", asyncio.Event())
