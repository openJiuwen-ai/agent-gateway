# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Common client capabilities and deployment assembly."""

import ssl
from collections.abc import AsyncIterator, Awaitable, Callable
from copy import deepcopy
from dataclasses import replace
from typing import Any

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.agent_client_mode import resolve_agent_server_client
from agent_gateway.common.client.agent_client import AgentServerClient
from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    ControlApplied,
    ControlInput,
    DispatchInput,
    EventStreamResult,
    Rejected,
    TargetSpec,
    UnaryResult,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.extensions_v2.business_streams import wrap_stream
from agent_gateway.southbound.control.local import RestartAgentServer
from agent_gateway.southbound.orchestration.static.router import StaticRouter


class SouthboundAgentClient(AgentServerClient):
    """Common northbound entry point with explicit deployment capabilities.

    agent_client_mode identifies the mode for application assembly and
    deployment configuration validation.
    Extension registration still validates configuration against extension IDs.

    shared_directory_layout indicates a shared single-user directory and is
    consumed during application business-policy selection.
    requires_initial_connection tells application.services to connect to the
    configured URI with retries during startup.
    managed_routing identifies managed per-user routing when selecting
    application policies.
    """

    agent_client_mode: str | None = None

    shared_directory_layout = False
    requires_initial_connection = False
    managed_routing = False

    @staticmethod
    def _dispatch_input(envelope: E2AEnvelope, *, mode: str, timeout: float | None = None) -> DispatchInput:
        return DispatchInput(
            context=BusinessContext(
                protocol=str(envelope.channel or "e2a"),
                phase="southbound_dispatch",
                session_id=envelope.session_id or None,
            ),
            method=envelope.method,
            params=deepcopy({key: value for key, value in (envelope.params or {}).items()
                             if key != "relay_session"}),
            mode=mode,
            timeout=timeout,
        )

    async def _execute_control_native(
        self, envelope: E2AEnvelope, value: ControlInput, *, timeout: float | None,
    ) -> ControlApplied | Rejected:
        if value.operation != "browser.runtime_restart" or value.target is not None:
            return Rejected("NOT_SUPPORTED", "unsupported native control operation or target")
        if "relay_session" in value.args:
            return Rejected("FORBIDDEN", "transport resources cannot be supplied by business handlers")
        current = replace(envelope, method=value.operation, params=deepcopy(dict(value.args)))
        response = await self._send_request_native(current, timeout=timeout)
        return ControlApplied({
            "ok": response.ok, "payload": response.payload, "metadata": response.metadata,
        })

    def _control_operation(
        self, envelope: E2AEnvelope, value: DispatchInput,
    ) -> tuple[ControlInput, Callable[[ControlInput], Awaitable[ControlApplied | Rejected]]]:
        async def native(control: ControlInput) -> ControlApplied | Rejected:
            return await self._execute_control_native(envelope, control, timeout=value.timeout)

        return ControlInput(value.context, "browser.runtime_restart"), native

    async def _execute_unary_business(
        self, envelope: E2AEnvelope, *, timeout: float | None,
    ) -> AgentResponse:
        if envelope.method != "browser.runtime_restart":
            return await self._send_request_native(envelope, timeout=timeout)

        async def native(value: ControlInput) -> ControlApplied | Rejected:
            return await self._execute_control_native(envelope, value, timeout=timeout)

        context = self._dispatch_input(envelope, mode="unary", timeout=timeout).context
        result = await invoke_business(
            "gateway.southbound_control",
            ControlInput(context, envelope.method, deepcopy(dict(envelope.params or {}))), native,
        )
        if isinstance(result, ControlApplied):
            return AgentResponse(
                request_id=envelope.request_id, channel_id=envelope.channel,
                ok=bool(result.state.get("ok", True)), payload=result.state.get("payload"),
                metadata=result.state.get("metadata"), agent_ref=envelope.agent_ref,
            )
        if not isinstance(result, Rejected):
            result = Rejected("INVALID_ARGUMENT", "unsupported control result")
        return AgentResponse(
            request_id=envelope.request_id, channel_id=envelope.channel, ok=False,
            payload={"code": result.code, "error": result.message},
        )

    async def _execute_dispatch_native(
        self, envelope: E2AEnvelope, value: DispatchInput,
    ) -> UnaryResult | EventStreamResult | Rejected:
        if value.mode not in ("unary", "stream") or value.headers:
            return Rejected("NOT_SUPPORTED", "native dispatch cannot apply mode or header overrides")
        from agent_gateway.southbound.orchestration.static.client import StaticAgentClient

        if value.target is not None and not (
            isinstance(self, StaticAgentClient) and isinstance(getattr(self, "_router", None), StaticRouter)
        ):
            return Rejected("NOT_SUPPORTED", "target overrides require static routing")
        if "relay_session" in value.params:
            return Rejected("FORBIDDEN", "transport resources cannot be supplied by business handlers")
        relay_session = (envelope.params or {}).get("relay_session")
        if value.mode == "stream" and relay_session is not None:
            return Rejected("NOT_SUPPORTED", "a live SSH relay cannot be streamed")
        if value.mode == "stream" and value.timeout is not None:
            return Rejected("NOT_SUPPORTED", "native stream cannot apply timeout overrides")
        params = deepcopy(dict(value.params))
        if relay_session is not None:
            if value.method != envelope.method:
                return Rejected("NOT_SUPPORTED", "cannot reroute a live SSH relay")
            params["relay_session"] = relay_session
        current = replace(envelope, method=value.method, params=params, is_stream=(value.mode == "stream"))
        if value.target is not None:
            if relay_session is not None or value.method == "browser.runtime_restart":
                return Rejected("NOT_SUPPORTED", "target override cannot apply to live relay or runtime control")
            if value.mode == "stream":
                return EventStreamResult(wrap_stream(
                    self._send_request_stream_native(current, target_spec=value.target), sources=(),
                ))
            return UnaryResult(await self._send_request_native(current, timeout=value.timeout, target_spec=value.target))
        if value.mode == "stream":
            return EventStreamResult(wrap_stream(self._send_request_stream_native(current), sources=()))
        return UnaryResult(await self._execute_unary_business(current, timeout=value.timeout))

    async def send_request(self, envelope: E2AEnvelope, *, timeout: float | None = None) -> AgentResponse:
        value = self._dispatch_input(envelope, mode="unary", timeout=timeout)

        async def native(current: DispatchInput) -> UnaryResult | EventStreamResult | Rejected:
            return await self._execute_dispatch_native(envelope, current)

        result = await invoke_business(
            "gateway.southbound_dispatch", value, native,
            operations={"gateway.southbound_control": self._control_operation(envelope, value)},
        )
        if isinstance(result, UnaryResult):
            return result.value
        if isinstance(result, EventStreamResult):
            await result.stream._finish()
            result = Rejected("INTERNAL_ERROR", "stream result for unary request")
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id=str(envelope.channel or "web"),
            ok=False,
            payload={"code": result.code, "error": result.message},
        )

    async def send_request_stream(self, envelope: E2AEnvelope) -> AsyncIterator[AgentResponseChunk]:
        value = self._dispatch_input(envelope, mode="stream")

        async def native(current: DispatchInput) -> UnaryResult | EventStreamResult | Rejected:
            return await self._execute_dispatch_native(envelope, current)

        result = await invoke_business(
            "gateway.southbound_dispatch", value, native,
            operations={"gateway.southbound_control": self._control_operation(envelope, value)},
        )
        if isinstance(result, EventStreamResult):
            try:
                async for chunk in result.stream:
                    yield chunk
            finally:
                await result.stream._finish()
        elif isinstance(result, UnaryResult):
            response = result.value
            yield AgentResponseChunk(
                request_id=response.request_id,
                channel_id=response.channel_id,
                payload=response.payload,
                is_complete=True,
            )
        else:
            yield AgentResponseChunk(
                request_id=str(envelope.request_id or ""),
                channel_id=str(envelope.channel or "web"),
                payload={"code": result.code, "error": result.message},
                is_complete=True,
            )


def assemble_client(
    extension: Any, *, mode: str, enterprise: bool, uri: str,
    ssl_context: ssl.SSLContext | None = None,
    restart_agentserver: RestartAgentServer | None = None,
) -> AgentServerClient:
    """Reuse extension-owned clients and select the default fixed deployment.

    Preserve extension-declared layout capabilities, except for the legacy
    WebSocket client whose layout is determined by deployment assembly.
    """
    from agent_gateway.routing.agent_client import WebSocketAgentServerClient

    def websocket_factory() -> AgentServerClient:
        if not enterprise:
            from agent_gateway.southbound.orchestration.static.client import build_static_client

            return build_static_client(
                uri, shared_directory_layout=True, ssl_context=ssl_context,
                restart_agentserver=restart_agentserver,
            )
        client = WebSocketAgentServerClient(
            ping_interval=20.0, ping_timeout=600.0, ssl_context=ssl_context,
        )
        client.shared_directory_layout = False
        return client

    client = resolve_agent_server_client(extension, mode=mode, websocket_factory=websocket_factory)
    if extension is not None and isinstance(client, WebSocketAgentServerClient):
        client.shared_directory_layout = False
    return client
