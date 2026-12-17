# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Register Manager config APIs onto the Gateway unified FastAPI app (WEB_PORT)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, FastAPI
from starlette.routing import Match

from agent_gateway.enterprise import is_enterprise

from ..routers.application_config_routers import application_config_router
from ..routers.instance_resource_routers import instance_resource_router
from ..routers.instance_routers import instance_router
from ..routers.quota_routers import quota_router
from ..routers.template_routers import templates_router

if TYPE_CHECKING:
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfile

logger = logging.getLogger(__name__)
_link_logger = logging.getLogger("gateway.mtls")

_PUBLIC_LINK_REJECTION_REASONS = {
    "request binding does not match authenticated deployment": "binding_mismatch",
    "peer certificate is not authorized for this binding and role": "peer_certificate_unauthorized",
    "authenticated TLS peer certificate is missing": "peer_certificate_missing",
    "link binding is not active": "binding_inactive",
}
_LINK_REJECTION_LOG_REASONS = {
    **_PUBLIC_LINK_REJECTION_REASONS,
    "link profile cannot be read": "profile_read_failed",
    "link TLS material cannot be read": "certificate_read_failed",
    "link certificate is not currently valid": "certificate_outside_validity",
    "binding changed; restart with the new identity": "binding_changed",
    "TLS material reference changed; restart with the new identity": "certificate_material_changed",
    "TLS material changed; restart with the new identity": "certificate_material_changed",
    "local certificate is not pinned for this role": "local_certificate_not_pinned",
}
_LINK_FILE_READ_REASONS = {
    "profile.json": "profile_read_failed",
    "ca.crt": "certificate_read_failed",
    "tls.crt": "certificate_read_failed",
    "tls.key": "certificate_read_failed",
}
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,64}")
_LINK_REJECTION_LOGGED = "jiuwenswarm.link_rejection_logged"


def _log_link_rejection(request, exc: ValueError | OSError, message: str) -> None:
    # The stream guard may call authorize again while terminating the same request.
    if request.scope.get(_LINK_REJECTION_LOGGED):
        return
    request.scope[_LINK_REJECTION_LOGGED] = True

    cause = exc.__cause__
    error = cause if isinstance(cause, (ValueError, OSError)) else exc
    default_reason = "authorization_failed"
    filename = "-"
    if isinstance(error, OSError):
        default_reason = "link_io_failed"
        if isinstance(error.filename, str):
            basename = Path(error.filename).name
            if basename in _LINK_FILE_READ_REASONS:
                filename = basename
                default_reason = _LINK_FILE_READ_REASONS[basename]

    request_id = request.headers.get("x-request-id", "")
    _link_logger.warning(
        "mTLS link rejected request_id=%s role=gateway reason=%s file=%s error=%s",
        request_id if _REQUEST_ID_PATTERN.fullmatch(request_id) else "-",
        _LINK_REJECTION_LOG_REASONS.get(message, default_reason),
        filename,
        type(error).__name__,
    )


def register_manager_config_routes(
    app: FastAPI, *, link_profile: LinkProfile | None = None,
) -> bool:
    """Register Manager config routers on an existing FastAPI app.

    Returns True when routes were registered.
    """
    if not is_enterprise():
        logger.info("[ManagerConfig] skipped: not enterprise edition")
        return False

    @app.get("/api/health", tags=["System"])
    async def system_health() -> dict[str, str]:
        return {"status": "ok"}

    v1 = APIRouter(prefix="/api/v1")

    @v1.get("/ready", tags=["System"])
    async def ready() -> dict[str, str]:
        return {"status": "ready"}

    health_routes = tuple(v1.routes)

    v1.include_router(templates_router, tags=["Templates"])
    v1.include_router(instance_router, tags=["Instances"])
    v1.include_router(instance_resource_router, tags=["Instance Resources"])
    v1.include_router(application_config_router, tags=["Application Config"])
    v1.include_router(quota_router, tags=["Quota"])
    app.include_router(v1)

    if link_profile is not None:
        from openjiuwen_runtime.foundation.security.link_profile import LinkProfileError
        from openjiuwen_runtime.foundation.security.link_stream_guard import LinkBindingMiddleware

        manager_routes = tuple(route for route in v1.routes if route not in health_routes)

        def authorize(request) -> None:
            role = "web-server"
            if any(route.matches(request.scope)[0] is Match.FULL for route in manager_routes):
                role = "manager"
            try:
                link_profile.authorize(request.scope, request.headers, gateway_peer_role=role)
            except (ValueError, OSError) as exc:
                message = str(exc)
                _log_link_rejection(request, exc, message)
                if message in _PUBLIC_LINK_REJECTION_REASONS:
                    raise
                raise LinkProfileError("link authorization failed") from None

        app.add_middleware(LinkBindingMiddleware, authorize=authorize)
    logger.info("[ManagerConfig] routes registered on unified WEB_PORT app")
    return True
