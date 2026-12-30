# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Immutable deployment facts resolved during Gateway startup."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from agent_gateway.southbound.orchestration.mode import RequestedMode

logger = logging.getLogger("gateway")

_DEFAULT_AGENT_CLIENT_TYPE = "websocket"
_DEFAULT_CLIENT_MODE = "websocket"
_AGENTOS_RUNTIME_PROFILE = "agentos"


def read_agent_client_type(config: dict[str, Any] | None) -> str:
    """Normalize gateway.agent_client.type; a missing value selects websocket."""
    gateway = config.get("gateway") if isinstance(config, dict) else None
    agent_client = gateway.get("agent_client") if isinstance(gateway, dict) else None
    if not isinstance(agent_client, dict):
        return _DEFAULT_AGENT_CLIENT_TYPE
    return str(agent_client.get("type") or _DEFAULT_AGENT_CLIENT_TYPE).strip().lower()


@dataclass(frozen=True)
class DeploymentProfile:
    """Read-only deployment facts gathered before any service object is created."""

    edition: str
    runtime_profile: str
    client_mode: str
    agent_client_type: str
    managed_routing: bool = False
    shared_directory_layout: bool = False
    requires_initial_connection: bool = False
    agent_client_mode: str | None = None

    @cached_property
    def requested_mode(self) -> RequestedMode:
        """只从这份画像的配置派生，保留 client_mode 字符串用于漂移诊断。"""
        return RequestedMode.parse(self.client_mode)

    @property
    def is_enterprise(self) -> bool:
        return self.edition == "enterprise"

    @property
    def is_agentos_runtime(self) -> bool:
        return self.runtime_profile == _AGENTOS_RUNTIME_PROFILE

    @property
    def is_router_client(self) -> bool:
        from agent_gateway.southbound.orchestration.mode import ROUTER_CLIENT_TYPES

        return self.agent_client_type in ROUTER_CLIENT_TYPES

    @property
    def user_plane_enabled(self) -> bool:
        return self.is_enterprise and self.requested_mode is RequestedMode.REQUIRE_RUNTIME


def _build_static_profile(config: dict[str, Any]) -> DeploymentProfile:
    from agent_gateway.southbound.orchestration.mode import read_agent_client_mode
    from agent_gateway.common.agentos_runtime import RUNTIME_PROFILE_ENV
    from agent_gateway.enterprise.edition import is_enterprise

    return DeploymentProfile(
        edition="enterprise" if is_enterprise() else "personal",
        runtime_profile=os.getenv(RUNTIME_PROFILE_ENV, "").strip().lower(),
        client_mode=read_agent_client_mode(),
        agent_client_type=read_agent_client_type(config),
    )


def _validate_static_profile(profile: DeploymentProfile, config: dict[str, Any]) -> None:
    from agent_gateway.southbound.orchestration.mode import validate_agent_client_configuration
    from agent_gateway.common.cron_settings import load_cron_store_settings
    from agent_gateway.common.etcd.client import etcd_ssl_context
    from agent_gateway.enterprise.user_plane_auth.enabled import (
        validate_user_plane_configuration,
    )

    etcd_ssl_context(load_cron_store_settings(config).endpoints)
    validate_agent_client_configuration(
        config, mode=profile.requested_mode, enterprise=profile.is_enterprise,
    )
    validate_user_plane_configuration(enabled=profile.user_plane_enabled)


def fixed_client_shared_directory_layout(profile: DeploymentProfile) -> bool:
    """Return the fixed-deployment directory layout declared by the profile."""
    return not profile.is_enterprise


def _resolve_client_capabilities(
    profile: DeploymentProfile, extension: Any, client: Any,
) -> dict[str, Any]:
    if extension is None:
        return {
            "managed_routing": False,
            "shared_directory_layout": fixed_client_shared_directory_layout(profile),
            "requires_initial_connection": True,
            "agent_client_mode": _DEFAULT_CLIENT_MODE,
        }
    if client is None:
        return {
            "managed_routing": False,
            "shared_directory_layout": False,
            "requires_initial_connection": False,
            "agent_client_mode": None,
        }
    return {
        "managed_routing": getattr(client, "managed_routing", False) is True,
        "shared_directory_layout": getattr(client, "shared_directory_layout", False) is True,
        "requires_initial_connection": getattr(
            client, "requires_initial_connection", False,
        ) is True,
        "agent_client_mode": getattr(client, "agent_client_mode", None),
    }


def resolve_deployment_profile(
    config: dict[str, Any] | None = None,
) -> DeploymentProfile:
    """Resolve static deployment facts and run startup fail-fast checks."""
    if config is None:
        from agent_gateway.common.config import get_config

        config = get_config() or {}
    profile = _build_static_profile(config)
    _validate_static_profile(profile, config)
    return profile


def finalize_deployment_profile(
    profile: DeploymentProfile,
    *,
    extension: Any,
    required_client_type: str | tuple[str, ...] | None = None,
) -> DeploymentProfile:
    """Freeze client capabilities from extension declarations after validation."""
    from agent_gateway.southbound.orchestration.mode import _validate_agent_client_declaration

    client = extension.get_client() if extension is not None else None
    _validate_agent_client_declaration(
        extension,
        selected_type=profile.agent_client_type,
        required_type=required_client_type,
        get_client=lambda: client,
    )
    capabilities = _resolve_client_capabilities(profile, extension, client)
    return replace(profile, **capabilities)


def log_deployment_profile_drift(profile: DeploymentProfile, client: Any) -> None:
    """Log migration drift between profile facts and legacy scenario reads."""
    from agent_gateway.southbound.orchestration.mode import read_agent_client_mode
    from agent_gateway.common.agentos_runtime import is_agentos_runtime
    from agent_gateway.enterprise.edition import is_enterprise
    from agent_gateway.routing.e2a_proxy import (
        is_agentos_routing_client,
        is_legacy_shared_directory_client,
    )

    legacy = {
        "edition": "enterprise" if is_enterprise() else "personal",
        "client_mode": read_agent_client_mode(),
        "agentos_runtime": is_agentos_runtime(),
        "managed_routing": is_agentos_routing_client(client),
        "shared_directory_layout": is_legacy_shared_directory_client(client),
        "requires_initial_connection": getattr(client, "requires_initial_connection", False) is True,
        "agent_client_mode": getattr(client, "agent_client_mode", None),
    }
    current = {
        "edition": profile.edition,
        "client_mode": profile.client_mode,
        "agentos_runtime": profile.is_agentos_runtime,
        "managed_routing": profile.managed_routing,
        "shared_directory_layout": profile.shared_directory_layout,
        "requires_initial_connection": profile.requires_initial_connection,
        "agent_client_mode": profile.agent_client_mode,
    }
    drift = {
        name: {"profile": current[name], "legacy": legacy[name]}
        for name in current
        if current[name] != legacy[name]
    }
    if drift:
        logger.warning("[App] deployment profile drift from legacy scenario facts: %s", drift)
