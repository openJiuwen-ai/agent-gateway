from __future__ import annotations

import json
import logging
from typing import Any, Iterable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from agent_gateway.channel_manager.web.web_http_proxy import validate_http_origin
from agent_gateway.enterprise.user_plane_auth.enabled import user_plane_enabled
from agent_gateway.extensions.registry import ExtensionRegistry
from agent_gateway.extensions.sdk.application_plugin import (
    ApplicationPluginExtension,
    PluginRpcError,
    WebSocketRouteContribution,
)


logger = logging.getLogger(__name__)

APPLICATION_PLUGIN_API_PREFIX = "/api/application-plugins"
MAX_PLUGIN_RPC_BODY_BYTES = 1_048_576
APPLICATION_PLUGIN_ASSET_HEADERS: dict[str, str] = {
    "Cache-Control": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "frame-ancestors 'self'",
}


def _plugins(registry: ExtensionRegistry | None) -> tuple[ApplicationPluginExtension, ...]:
    if registry is None:
        return ()
    return registry.get_application_plugins()


def application_plugin_manifest(registry: ExtensionRegistry | None) -> dict[str, Any]:
    entries: list[dict[str, Any]] = []
    for plugin in _plugins(registry):
        metadata = plugin.metadata
        plugin_id = plugin.plugin_id or metadata.id
        contributions = plugin.frontend_contributions()
        if not contributions:
            entries.append({
                "plugin_id": plugin_id,
                "plugin_version": metadata.version,
                "description": metadata.description,
                "permissions": list(metadata.permissions),
                "enabled": plugin.is_enabled(),
                "id": f"{plugin_id}:management",
                "nav_key": f"app:{plugin_id}",
                "title": metadata.name or plugin_id,
                "title_i18n_key": "",
                "render_mode": "none",
                "component": "",
                "position": 1000,
            })
        for contribution in contributions:
            item = {
                "plugin_id": plugin_id,
                "plugin_version": metadata.version,
                "description": metadata.description,
                "permissions": list(metadata.permissions),
                "enabled": plugin.is_enabled(),
                "id": contribution.id,
                "nav_key": contribution.nav_key,
                "title": contribution.title,
                "title_i18n_key": contribution.title_i18n_key,
                "render_mode": contribution.render_mode,
                "component": contribution.component,
                "position": contribution.position,
            }
            if contribution.entrypoint:
                item["entry_url"] = (
                    f"{APPLICATION_PLUGIN_API_PREFIX}/{plugin_id}/assets/"
                    f"{contribution.entrypoint.lstrip('/')}"
                )
            entries.append(item)
    entries.sort(key=lambda item: (int(item["position"]), str(item["nav_key"])))
    return {"api_version": 1, "plugins": entries}


def _plugin_or_404(
    registry: ExtensionRegistry | None,
    plugin_id: str,
) -> ApplicationPluginExtension:
    plugin = registry.get_application_plugin(plugin_id) if registry is not None else None
    if plugin is None:
        raise HTTPException(status_code=404, detail="application plugin not found")
    return plugin


def iter_websocket_routes(
    registry: ExtensionRegistry | None,
) -> Iterable[tuple[str, WebSocketRouteContribution]]:
    for plugin in _plugins(registry):
        for route in plugin.websocket_routes():
            yield plugin.plugin_id or plugin.metadata.id, route


async def _decide_plugin_http_identity(
    request: Request,
) -> tuple[JSONResponse | None, dict[str, Any] | None]:
    """Authenticate an enterprise user-plane HTTP RPC request fail-closed."""
    if not user_plane_enabled():
        return None, None
    from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
        RequestFacts,
        UserPlaneUnavailable,
        UserPlaneVerdict,
        get_user_plane_gate,
    )

    try:
        verdict = await get_user_plane_gate().decide(
            RequestFacts(
                path=request.url.path,
                headers=request.headers,
                query=request.query_params,
            ),
            websocket=False,
        )
    except UserPlaneUnavailable as exc:
        logger.warning(
            "application plugin HTTP RPC denied path=%s reason=user_plane_unavailable detail=%s",
            request.url.path,
            exc,
        )
        verdict = UserPlaneVerdict.unavailable()
    if verdict.allowed and verdict.identity is not None:
        return None, dict(verdict.identity.scope, user_id=verdict.identity.user_id)
    logger.warning(
        "application plugin HTTP RPC denied path=%s status=%s code=%s",
        request.url.path,
        verdict.status,
        verdict.code,
    )
    return JSONResponse({"detail": verdict.message}, status_code=verdict.status), None


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    """Read request body up to ``max_bytes``, rejecting oversized payloads early with 413."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="invalid Content-Length header") from exc
        if declared < 0:
            raise HTTPException(status_code=400, detail="invalid Content-Length header")
        if declared > max_bytes:
            raise HTTPException(status_code=413, detail="request body too large")
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail="request body too large")
        chunks.append(chunk)
    return b"".join(chunks)


def mount_application_plugin_http_routes(
    app: FastAPI,
    registry: ExtensionRegistry | None,
) -> None:
    @app.get(APPLICATION_PLUGIN_API_PREFIX)
    async def list_application_plugins() -> dict[str, Any]:
        return application_plugin_manifest(registry)

    @app.post(f"{APPLICATION_PLUGIN_API_PREFIX}/{{plugin_id}}/rpc")
    async def application_plugin_rpc(plugin_id: str, request: Request) -> Response:
        origin_error = validate_http_origin(request)
        if origin_error is not None:
            return origin_error
        rejection, identity = await _decide_plugin_http_identity(request)
        if rejection is not None:
            return rejection
        plugin = _plugin_or_404(registry, plugin_id)
        if not plugin.is_enabled() or not plugin.supports_http_rpc():
            raise HTTPException(
                status_code=404,
                detail="application plugin HTTP RPC is unavailable",
            )
        raw_body = await _read_bounded_body(request, MAX_PLUGIN_RPC_BODY_BYTES)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="invalid JSON body") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="RPC request body must be a JSON object")
        method = payload.get("method")
        if not isinstance(method, str) or not method.strip():
            raise HTTPException(status_code=400, detail="RPC method must be a non-empty string")
        params = payload.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            raise HTTPException(status_code=400, detail="RPC params must be a JSON object")
        try:
            result = await plugin.handle_http_rpc(
                method.strip(),
                params,
                identity=identity,
            )
        except PluginRpcError as exc:
            return JSONResponse(
                {"ok": False, "code": exc.code, "error": exc.message},
                status_code=exc.status_code,
            )
        if isinstance(result, Response):
            return result
        if result is None:
            raise HTTPException(
                status_code=404,
                detail="application plugin HTTP RPC is unavailable",
            )
        return JSONResponse({"ok": True, "payload": result})

    @app.get(f"{APPLICATION_PLUGIN_API_PREFIX}/{{plugin_id}}/assets/{{asset_path:path}}")
    async def application_plugin_asset(plugin_id: str, asset_path: str) -> FileResponse:
        plugin = _plugin_or_404(registry, plugin_id)
        root = plugin.frontend_asset_root()
        if root is None:
            raise HTTPException(status_code=404, detail="plugin has no frontend assets")
        root = root.resolve()
        target = (root / asset_path).resolve()
        try:
            target.relative_to(root)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail="asset not found") from exc
        if not target.is_file():
            raise HTTPException(status_code=404, detail="asset not found")
        return FileResponse(target, headers=APPLICATION_PLUGIN_ASSET_HEADERS)
