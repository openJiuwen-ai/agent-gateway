# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServerClient - 与 AgentServer 通信的客户端接口（南北向契约）。

本契约以 Gateway 为唯一实现；母仓 ``jiuwenswarm.common.client.agent_client``
保留转发别名。实现方（WebSocket / AgentOS Router 等）各自持有。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from copy import copy, deepcopy
from dataclasses import fields, is_dataclass, replace
from typing import Any, AsyncIterator, Awaitable, Callable

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    ControlApplied,
    ControlInput,
    DispatchInput,
    EventStreamResult,
    Rejected,
    UnaryResult,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.extensions_v2.business_streams import ManagedStream, wrap_stream


def is_failed_agent_chunk(chunk: object) -> bool:
    """Recognize runtime, chat and legacy terminal errors without mutating the payload."""
    if getattr(chunk, "ok", True) is False:
        return True
    payload = getattr(chunk, "payload", None)
    if not isinstance(payload, dict):
        return False
    event = payload.get("event_type")
    return event in ("chat.error", "runtime.error") or (
        event in (None, "") and bool(getattr(chunk, "is_complete", False)) and "error" in payload
    )


class AgentServerClient(ABC):
    """Client contract for sending E2A requests to AgentServer."""

    async def start(
        self,
        uri: str,
        *,
        connect_with_retry: Callable[..., Awaitable[None]],
        max_retries: int,
        interval: float,
    ) -> None:
        """Initialize the client using its startup connection policy."""
        if getattr(self, "requires_initial_connection", False) is True:
            await connect_with_retry(self, uri, max_retries=max_retries, interval=interval)
        else:
            await self.connect("")

    @abstractmethod
    async def connect(self, uri: str) -> None:
        """Initialize the transport for the supplied target, if required."""
        ...

    @abstractmethod
    async def disconnect(self) -> None:
        """断开连接."""
        ...

    @abstractmethod
    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        """缓存或更新服务端配置快照，供自定义 client 后续使用."""
        ...

    @abstractmethod
    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        """发送 E2A 信封，等待完整响应.

        Args:
            envelope: E2A 信封.
            timeout: 等待响应的上限（秒）。``None`` 时使用客户端默认值。
                调用方可传入更大的值以覆盖默认上限（例如 cron 任务的
                ``timeout_seconds``），使任务自身的超时真正生效，而非被内层
                默认值提前截断.
        """
        ...

    async def update_channel_config(self, channels: dict[str, Any]) -> bool:
        """Synchronize selected channel settings with the target AgentServer."""
        from uuid import uuid4

        from e2a.message import ReqMethod

        response = await self.send_request(E2AEnvelope(
            request_id=uuid4().hex,
            channel="web",
            method=ReqMethod.JIUWENMATE_CHANNEL_CONFIG_SYNC.value,
            params={"channels": channels},
        ))
        return bool(getattr(response, "ok", False))

    @abstractmethod
    async def send_request_stream(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        """发送 E2A 信封，流式接收响应."""
        ...


class SouthboundAgentClient(AgentServerClient):
    """Common northbound entry point with explicit deployment capabilities.

    agent_client_mode identifies the mode for application assembly and
    deployment configuration validation.
    Extension registration still validates configuration against extension IDs.

    shared_directory_layout indicates a shared single-user directory and is
    consumed during application business-policy selection.
    requires_initial_connection selects the fixed-target handshake policy
    used by AgentServerClient.start().
    managed_routing identifies managed per-user routing when selecting
    application policies.
    """

    agent_client_mode: str | None = None

    shared_directory_layout = False
    requires_initial_connection = False
    managed_routing = False

    @staticmethod
    def _dispatch_input(envelope: E2AEnvelope, *, mode: str, timeout: float | None = None) -> DispatchInput:
        channel = getattr(envelope, "channel", None)
        session_id = getattr(envelope, "session_id", None)
        params = getattr(envelope, "params", None) or {}
        return DispatchInput(
            context=BusinessContext(
                protocol=str(channel or "e2a"),
                phase="southbound_dispatch",
                session_id=session_id or None,
            ),
            method=envelope.method,
            params=deepcopy({key: value for key, value in params.items() if key != "relay_session"}),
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
            ControlInput(context, envelope.method, deepcopy(dict(envelope.params or {}))),
            native,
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
        if value.target is not None:
            return Rejected("NOT_SUPPORTED", "target overrides require static routing")
        if "relay_session" in value.params:
            return Rejected("FORBIDDEN", "transport resources cannot be supplied by business handlers")
        relay_session = (getattr(envelope, "params", None) or {}).get("relay_session")
        if value.mode == "stream" and relay_session is not None:
            return Rejected("NOT_SUPPORTED", "a live SSH relay cannot be streamed")
        if value.mode == "stream" and value.timeout is not None:
            return Rejected("NOT_SUPPORTED", "native stream cannot apply timeout overrides")
        params = deepcopy(dict(value.params))
        if relay_session is not None:
            if value.method != envelope.method:
                return Rejected("NOT_SUPPORTED", "cannot reroute a live SSH relay")
            params["relay_session"] = relay_session
        if is_dataclass(envelope):
            changes = {"method": value.method, "params": params}
            if "is_stream" in {field.name for field in fields(envelope)}:
                changes["is_stream"] = value.mode == "stream"
            current = replace(envelope, **changes)
        else:
            current = copy(envelope)
            current.method = value.method
            current.params = params
            if hasattr(current, "is_stream"):
                current.is_stream = value.mode == "stream"
        if value.mode == "stream":
            return EventStreamResult(wrap_stream(self._send_request_stream_native(current), sources=()))
        return UnaryResult(await self._execute_unary_business(current, timeout=value.timeout))

    @staticmethod
    def _unwrap_dispatch_result(
        result: UnaryResult | EventStreamResult | Rejected,
    ) -> AgentResponse | ManagedStream | Rejected:
        if isinstance(result, UnaryResult):
            if isinstance(result.value, AgentResponse):
                return result.value
            return Rejected("INTERNAL_ERROR", "invalid unary dispatch result")
        if isinstance(result, EventStreamResult):
            if isinstance(result.stream, ManagedStream):
                return result.stream
            return Rejected("INTERNAL_ERROR", "invalid stream dispatch result")
        if isinstance(result, Rejected):
            return result
        return Rejected("INTERNAL_ERROR", "invalid dispatch result")

    async def send_request(self, envelope: E2AEnvelope, *, timeout: float | None = None) -> AgentResponse:
        value = self._dispatch_input(envelope, mode="unary", timeout=timeout)

        async def native(current: DispatchInput) -> UnaryResult | EventStreamResult | Rejected:
            return await self._execute_dispatch_native(envelope, current)

        result = await invoke_business(
            "gateway.southbound_dispatch", value, native,
            operations={"gateway.southbound_control": self._control_operation(envelope, value)},
        )
        result = self._unwrap_dispatch_result(result)
        if isinstance(result, AgentResponse):
            return result
        if isinstance(result, ManagedStream):
            await result._finish()
            result = Rejected("INTERNAL_ERROR", "stream result for unary request")
        return AgentResponse(
            request_id=str(getattr(envelope, "request_id", None) or ""),
            channel_id=str(getattr(envelope, "channel", None) or "web"),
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
        result = self._unwrap_dispatch_result(result)
        if isinstance(result, ManagedStream):
            try:
                async for chunk in result:
                    yield chunk
            finally:
                await result._finish()
        elif isinstance(result, AgentResponse):
            yield AgentResponseChunk(
                request_id=result.request_id,
                channel_id=result.channel_id,
                payload=result.payload,
                is_complete=True,
            )
        else:
            yield AgentResponseChunk(
                request_id=str(getattr(envelope, "request_id", None) or ""),
                channel_id=str(getattr(envelope, "channel", None) or "web"),
                payload={"code": result.code, "error": result.message},
                is_complete=True,
            )


async def update_agent_channel_config(client: Any, channels: dict[str, Any]) -> bool:
    """Invoke the update contract, adapting clients from older extensions."""
    update = getattr(client, "update_channel_config", None)
    # Older managed extensions expose fanout without implementing the update
    # contract. Explicit overrides take precedence over this compatibility path.
    inherited_update = getattr(update, "__func__", None) is AgentServerClient.update_channel_config
    if not callable(update) or inherited_update:
        if getattr(client, "managed_routing", False) is True:
            fanout = getattr(client, "sync_channel_config", None)
            return bool(await fanout(channels)) if callable(fanout) else False
    if callable(update):
        return await update(channels)
    return await AgentServerClient.update_channel_config(client, channels)
