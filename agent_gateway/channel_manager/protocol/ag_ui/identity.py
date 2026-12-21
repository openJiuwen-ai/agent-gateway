# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Enterprise user-plane admission and identity projection for AG-UI runs."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any

from starlette.requests import Request

from agent_gateway.common.request_identity import USER_GROUPS_METADATA_KEY, build_message_metadata

from .store import AGUIError

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AgUIIdentity:
    """Only the verified routing fields survive admission. Never retain session credentials."""

    user_id: str
    group_id: str
    bot_id: str
    user_groups: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "user_groups", MappingProxyType(dict(self.user_groups)))

    def storage_principal(self) -> str:
        """Scope thread and run IDs independently of credentials and organization display names."""
        return json.dumps(["ag-ui:v1", self.group_id, self.bot_id, self.user_id], separators=(",", ":"))

    def e2a_metadata(self) -> dict[str, Any]:
        return build_message_metadata(
            user_id=self.user_id,
            routing={"group_id": self.group_id, "bot_id": self.bot_id},
            extra={USER_GROUPS_METADATA_KEY: dict(self.user_groups)},
        )


def _unavailable() -> AGUIError:
    return AGUIError("Agent admission is unavailable", "SERVICE_UNAVAILABLE", 503)


async def resolve_enterprise_identity(request: Request, body: dict) -> AgUIIdentity:
    """Check the platform session, instance and Agent before touching thread state."""
    try:
        return await _admit_run(request, body)
    except AGUIError:
        raise
    except Exception as exc:
        # Dependency errors may include credentials, SQL or request data.
        logger.warning("AG-UI admission unavailable error=%s", type(exc).__name__)
        raise _unavailable() from None


async def _admit_run(request: Request, body: dict) -> AgUIIdentity:
    from agent_gateway.channel_manager.web.web_http_dispatch import decide_user_plane_http
    from agent_gateway.enterprise.user_plane_auth.enabled import AG_UI_RUN_PATH
    from agent_gateway.enterprise.user_plane_auth.platform_session_authenticator import GROUPS_KEY
    from agent_gateway.extensions.auth.authorization import AuthorizationRequest, Outcome
    from agent_gateway.extensions.runtime_management_extension.agent_authorization import (
        AGENT_RESOURCE,
        AgentAdmissionAuthorizer,
    )

    # Keep multi-value containers intact for reconciliation. The mounted URL may include a root path.
    verdict = await decide_user_plane_http(
        path=AG_UI_RUN_PATH, headers=request.headers, query=request.query_params, body=body,
    )
    if verdict is None:
        raise _unavailable()
    if not verdict.allowed:
        raise AGUIError(verdict.message, verdict.code, verdict.status)
    principal = verdict.identity
    if principal is None or not principal.user_id or principal.user_id != principal.user_id.strip():
        raise _unavailable()
    group_id = principal.scope.get("group_id")
    bot_id = principal.scope.get("bot_id")
    if not group_id or not bot_id:
        raise AGUIError("Agent scope required", "AGENT_SCOPE_REQUIRED", 403)
    groups = principal.extensions.get(GROUPS_KEY)
    if not isinstance(groups, Mapping) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in groups.items()
    ):
        raise _unavailable()

    # A run may short-circuit in a business extension before any E2A call. Require write
    # admission here as well as the normal per-operation checks on the southbound path.
    scope = {"user_id": principal.user_id, "group_id": group_id, "bot_id": bot_id}
    admission = AuthorizationRequest(
        principal=replace(principal, scope=scope, extensions={GROUPS_KEY: groups}),
        operation="chat.send",
        resource=(AGENT_RESOURCE, bot_id),
        scope=scope,
    )
    decision = await AgentAdmissionAuthorizer().evaluate(admission)
    if decision.outcome is Outcome.DENY:
        if decision.legacy and decision.legacy[1] == "SERVICE_UNAVAILABLE":
            raise _unavailable()
        raise AGUIError("Agent access denied", "FORBIDDEN", 403)
    if decision.outcome is not Outcome.ALLOW:
        raise _unavailable()
    return AgUIIdentity(principal.user_id, group_id, bot_id, groups)
