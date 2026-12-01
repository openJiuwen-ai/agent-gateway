# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Register Manager config APIs onto the Gateway unified FastAPI app (WEB_PORT)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, FastAPI
from starlette.routing import Match

from agent_gateway.common.security.link_mtls import (
    LinkMTLSConfig,
)
from agent_gateway.enterprise import is_enterprise

from ..routers.application_config_routers import application_config_router
from ..routers.instance_resource_routers import instance_resource_router
from ..routers.instance_routers import instance_router
from ..routers.quota_routers import quota_router
from ..routers.template_routers import templates_router

logger = logging.getLogger(__name__)

def register_manager_config_routes(app: FastAPI) -> bool:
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

    link = LinkMTLSConfig.from_env()
    if link.enforced:
        from openjiuwen_runtime.foundation.security.link_stream_guard import LinkBindingMiddleware

        manager_routes = tuple(route for route in v1.routes if route not in health_routes)

        def authorize(request) -> None:
            role = "web-server"
            if any(route.matches(request.scope)[0] is Match.FULL for route in manager_routes):
                role = "manager"
            link.profile.authorize(request.scope, request.headers, gateway_peer_role=role)

        app.add_middleware(LinkBindingMiddleware, authorize=authorize)
    logger.info("[ManagerConfig] routes registered on unified WEB_PORT app")
    return True
