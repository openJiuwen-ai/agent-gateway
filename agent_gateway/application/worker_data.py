# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Assemble the existing data handlers for the internal single-AS Worker test host."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from functools import partial
import json
import logging

from fastapi import FastAPI, Request, WebSocket
from starlette.responses import PlainTextResponse

from agent_gateway.application.inbound import (
    MessagePreprocessor, _inject_session_work_mode, _normalize_gateway_message,
)
from agent_gateway.auth.passthrough import MODEL_AUTH_PARAM_KEY
from agent_gateway.common.ingress_identity import LocalIdentityPolicy, resolve_local_identity
from agent_gateway.transport.protocol_connection_runtime import ProtocolConnectionRuntime
from agent_gateway.transport.web_protocol_runtime import WebProtocolRuntime

logger = logging.getLogger("gateway")
_DATA_METHODS = frozenset({
    "chat.send", "chat.interrupt", "chat.resume", "connection.status", "history.get",
})
_ACP_METHODS = frozenset({"initialize", "session/new", "session/prompt", "session/cancel"})


class _DisabledAccounts:
    async def remember(self, session_id, credential_ref, model_name):
        raise RuntimeError("account bindings are not enabled in the Worker")

    async def lookup(self, session_id):
        return None

    async def model_auth_for_binding(self, binding):
        return None

    async def request_model_auth(self, auth_session, model_name):
        return None

    async def credential_update_for_ref(self, credential_ref):
        return None

    async def credential_ref_for_login_session(self, auth_session):
        return None

    async def model_auth_for_ref(self, credential_ref):
        return None


def is_data_frame(raw: str | bytes, *, acp: bool = False) -> bool:
    """Keep unadapted login, configuration and Cron out of this Worker host."""
    try:
        frame = json.loads(raw)
    except (ValueError, RecursionError):
        return False
    if not isinstance(frame, dict):
        return False
    method = frame.get("method")
    methods = _ACP_METHODS if acp and frame.get("jsonrpc") == "2.0" else _DATA_METHODS
    if not isinstance(method, str) or method not in methods:
        return False
    params = frame.get("params")
    if not isinstance(params, dict):
        return True
    return not (
        any(key in params for key in (MODEL_AUTH_PARAM_KEY, "credential_ref", "_jiuwen_auth_session"))
        or any(params.get(key) == "huawei-maas-login" for key in ("source", "model_source"))
    )


def _build_web_app(channel):
    from agent_gateway.channel_manager.web import web_channel_app
    from agent_gateway.common.ingress_identity import IngressIdentityError

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    policy = LocalIdentityPolicy()

    @app.middleware("http")
    async def bind_http_identity(request: Request, call_next):
        try:
            identity = resolve_local_identity(request.scope["query_string"], request.scope["headers"],
                                              entry="http", policy=policy)
        except IngressIdentityError:
            return PlainTextResponse("invalid user identity", status_code=400)
        request.state.agentos_user_id = identity.business_user_id
        return await call_next(request)

    @app.get("/healthz")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.websocket("/ws")
    async def web(websocket: WebSocket) -> None:
        try:
            identity = resolve_local_identity(websocket.scope["query_string"], websocket.scope["headers"],
                                              entry="web", policy=policy)
        except IngressIdentityError:
            await websocket.close(code=1008)
            return
        await web_channel_app._serve_channel_websocket(
            channel, websocket, local_user_id=identity.business_user_id or "",
            frame_allowed=is_data_frame,
        )

    return app


async def _reject_config(*args, **kwargs) -> None:
    raise RuntimeError("configuration changes are not enabled in the Worker")


async def _no_refresh(_message) -> None:
    pass


async def _stop_northbound(web: WebProtocolRuntime, protocol: ProtocolConnectionRuntime) -> None:
    # Let both runtimes finish even if one reports a real cleanup failure.
    results = await asyncio.gather(web.stop(), protocol.stop(), return_exceptions=True)
    failures = [result for result in results if isinstance(result, BaseException)]
    if failures:
        raise BaseExceptionGroup("Worker northbound cleanup failed", failures)


@asynccontextmanager
async def data_worker(agent_server_url: str):
    from agent_gateway.application.preparation import callback_framework
    from agent_gateway.application.tui_acp import assemble_tui_acp
    from agent_gateway.application.web import assemble_web
    from agent_gateway.channel_manager.channel_manager import ChannelManager
    from agent_gateway.extensions.registry import ExtensionRegistry
    from agent_gateway.message_handler.message_handler import MessageHandler
    from agent_gateway.routing.third_agent import get_unsupported_third_agent
    from agent_gateway.southbound.orchestration.client import assemble_client

    async with AsyncExitStack() as cleanup:
        registry = ExtensionRegistry.create_instance(
            callback_framework=None, callback_framework_factory=callback_framework, config={}, logger=logger,
        )
        cleanup.callback(ExtensionRegistry.reset_instance)
        client = assemble_client(None, mode="websocket", enterprise=False, uri=agent_server_url)
        cleanup.push_async_callback(client.disconnect)
        await client.connect(agent_server_url)
        accounts = _DisabledAccounts()
        handler = MessageHandler(client, session_login_bindings=accounts)
        handler.set_credential_access(accounts)
        manager = ChannelManager(handler, config={})
        handler.set_channel_manager(manager)
        cleanup.push_async_callback(handler.stop_forwarding)
        await handler.start_forwarding()
        cleanup.push_async_callback(manager.stop_dispatch)
        await manager.start_dispatch()
        preprocessor = MessagePreprocessor(
            _no_refresh, partial(_normalize_gateway_message, apply_model_auth=False), _inject_session_work_mode,
        )
        web, _ = assemble_web(
            agent_client=client, message_handler=handler, channel_manager=manager,
            extension_registry=registry, on_config_saved=_reject_config, heartbeat_service=None,
            cron_controller=None, heartbeat_controller=None, updater_service=None,
            host="127.0.0.1", port=0, path="/ws", ws_permessage_deflate=False,
            preprocessor=preprocessor, log_stage=lambda _stage: None,
        )
        cleanup.push_async_callback(web.stop)
        tui = await assemble_tui_acp(
            agent_client=client, message_handler=handler, channel_manager=manager,
            third_agent=get_unsupported_third_agent(), on_config_saved=_reject_config,
            cron_controller=None, heartbeat_controller=None, preprocessor=preprocessor,
            log_stage=lambda _stage: None,
        )
        cleanup.push_async_callback(tui.stop)
        await tui.tui_channel.start()
        web_app = _build_web_app(web)
        web_runtime = WebProtocolRuntime(web_app, ws_per_message_deflate=False, single_request_http=True)
        protocol = ProtocolConnectionRuntime(tui.protocol_runtime, frame_allowed=is_data_frame, stop_timeout=5)
        cleanup.push_async_callback(_stop_northbound, web_runtime, protocol)
        await web_runtime.start()
        await protocol.start()
        yield {"web-http": web_runtime, "web-ws": _WebSocketAdopter(web_runtime), "protocol": protocol}, web_runtime


class _WebSocketAdopter:
    def __init__(self, runtime: WebProtocolRuntime) -> None:
        self._runtime = runtime

    async def adopt(self, sock, prefix: bytes) -> None:
        await self._runtime.adopt(sock, prefix, protocol="websocket")
