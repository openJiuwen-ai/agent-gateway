# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Immutable deployment facts resolved during Gateway startup."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

_DEFAULT_AGENT_CLIENT_TYPE = "websocket"
_AGENTOS_RUNTIME_PROFILE = "agentos"
_RUNTIME_CLIENT_MODE = "runtime"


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
    agent_client_mode: str
    agent_client_type: str

    @property
    def is_enterprise(self) -> bool:
        return self.edition == "enterprise"

    @property
    def is_agentos_runtime(self) -> bool:
        return self.runtime_profile == _AGENTOS_RUNTIME_PROFILE

    @property
    def is_router_client(self) -> bool:
        from agent_gateway.agent_client_mode import ROUTER_CLIENT_TYPES

        return self.agent_client_type in ROUTER_CLIENT_TYPES

    @property
    def user_plane_enabled(self) -> bool:
        return self.is_enterprise and self.agent_client_mode == _RUNTIME_CLIENT_MODE


def _build_static_profile(config: dict[str, Any]) -> DeploymentProfile:
    from agent_gateway.agent_client_mode import read_agent_client_mode
    from agent_gateway.common.agentos_runtime import RUNTIME_PROFILE_ENV
    from agent_gateway.enterprise.edition import is_enterprise

    return DeploymentProfile(
        edition="enterprise" if is_enterprise() else "personal",
        runtime_profile=os.getenv(RUNTIME_PROFILE_ENV, "").strip().lower(),
        agent_client_mode=read_agent_client_mode(),
        agent_client_type=read_agent_client_type(config),
    )


def _validate_static_profile(profile: DeploymentProfile, config: dict[str, Any]) -> None:
    from agent_gateway.agent_client_mode import validate_agent_client_configuration
    from agent_gateway.common.cron_settings import load_cron_store_settings
    from agent_gateway.common.etcd.client import etcd_ssl_context
    from agent_gateway.enterprise.user_plane_auth.enabled import (
        validate_user_plane_configuration,
    )

    etcd_ssl_context(load_cron_store_settings(config).endpoints)
    validate_agent_client_configuration(
        config, mode=profile.agent_client_mode, enterprise=profile.is_enterprise,
    )
    validate_user_plane_configuration(enabled=profile.user_plane_enabled)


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
