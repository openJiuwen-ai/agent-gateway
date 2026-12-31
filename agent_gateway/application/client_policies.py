# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Select northbound business policies from resolved deployment profile."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from agent_gateway.startup.deployment_profile import DeploymentProfile


def _managed_routing(profile: DeploymentProfile) -> bool:
    return profile.managed_routing is True


def _shared_directory_layout(profile: DeploymentProfile) -> bool:
    return profile.shared_directory_layout is True


def select_web_frame_projector(profile: DeploymentProfile) -> Callable[[Any], Any]:
    if _managed_routing(profile):
        from agent_gateway.channel_manager.web.agentos_compat import project_agentos_web_frame

        return project_agentos_web_frame
    return _identity_frame


def _identity_frame(frame: Any) -> Any:
    return frame


def select_attachment_overwrite(profile: DeploymentProfile) -> bool:
    """Avoid overwriting files in isolated per-user workspaces."""
    return not _managed_routing(profile)


def select_im_attachment_guard(profile: DeploymentProfile) -> Callable[[], None]:
    if _managed_routing(profile):
        return _require_authenticated_im_route
    return _allow_im_attachment


def _require_authenticated_im_route() -> None:
    raise RuntimeError("IM attachment routing requires an authenticated AgentOS user_id")


def _allow_im_attachment() -> None:
    pass


def select_gateway_config_location(profile: DeploymentProfile) -> bool:
    """Whether enterprise Gateway owns config/models for this deployment.

    The profile-based path assumes the client is already assembled during
    startup. Scenarios where the client may still be ``None`` use the
    ``select_web_handler_policies_from_client`` family instead.
    """
    return (
        profile.agent_client_mode == "runtime"
        or _shared_directory_layout(profile)
    )


def select_container_file_backend(
    profile: DeploymentProfile, client: Any,
) -> Any:
    """Return the backend admitted to same-port container file routes."""
    if not _managed_routing(profile):
        return None
    return client


@dataclass(frozen=True)
class WebHandlerPolicies:
    gateway_owns_config: bool
    # 交互历史意图：目录/附件选择器经 E2A 转发时由 Gateway 写入 interactive。
    native_file_picker: bool
    personal_cron_browser: bool
    inherit_cron_project: bool
    install_external_cli: bool
    restore_local_a4p_route: bool


def select_web_handler_policies(profile: DeploymentProfile) -> WebHandlerPolicies:
    shared = _shared_directory_layout(profile)
    return WebHandlerPolicies(
        gateway_owns_config=select_gateway_config_location(profile),
        native_file_picker=shared,
        personal_cron_browser=shared,
        inherit_cron_project=shared,
        install_external_cli=shared,
        restore_local_a4p_route=shared,
    )


def select_harmonyos_local_execution(profile: DeploymentProfile) -> bool:
    return _shared_directory_layout(profile)


# Compatibility helpers for channels constructed directly without startup profile.
def _legacy_shared_directory_layout(client: Any) -> bool:
    from agent_gateway.routing.e2a_proxy import is_legacy_shared_directory_client

    return is_legacy_shared_directory_client(client)


def _legacy_managed_routing(client: Any) -> bool:
    from agent_gateway.routing.e2a_proxy import is_agentos_routing_client

    return is_agentos_routing_client(client)


def select_web_frame_projector_from_client(client: Any) -> Callable[[Any], Any]:
    if _legacy_managed_routing(client):
        from agent_gateway.channel_manager.web.agentos_compat import project_agentos_web_frame

        return project_agentos_web_frame
    return _identity_frame


def select_attachment_overwrite_from_client(client: Any) -> bool:
    return not _legacy_managed_routing(client)


def select_im_attachment_guard_from_client(client: Any) -> Callable[[], None]:
    if _legacy_managed_routing(client):
        return _require_authenticated_im_route
    return _allow_im_attachment


def select_container_file_backend_from_client(client: Any) -> Any:
    return client if _legacy_managed_routing(client) else None


def select_web_handler_policies_from_client(client: Any) -> WebHandlerPolicies:
    from agent_gateway.southbound.orchestration.mode import is_runtime_agent_client

    shared = _legacy_shared_directory_layout(client)
    return WebHandlerPolicies(
        gateway_owns_config=client is None or is_runtime_agent_client(client) or shared,
        native_file_picker=shared,
        personal_cron_browser=shared,
        inherit_cron_project=shared,
        install_external_cli=shared,
        restore_local_a4p_route=shared,
    )


def select_harmonyos_local_execution_from_client(client: Any) -> bool:
    return _legacy_shared_directory_layout(client)
