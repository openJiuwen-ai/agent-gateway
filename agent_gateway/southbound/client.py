# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AgentServerClient - 与 AgentServer 通信的客户端接口（南北向契约）。

扩展可直接实现 AgentServerClient。Static、Managed 和 Delegated 通过
SouthboundAgentClient 复用业务分发，并分别实现单次和流式发送。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from abc import ABC, abstractmethod
from collections.abc import Mapping
from copy import copy, deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import Any, AsyncIterator, Awaitable, Callable

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.extensions_v2.business_models import (
    BusinessContext,
    ControlApplied,
    ControlInput,
    ControlValue,
    DispatchInput,
    EventStreamResult,
    Rejected,
    UnaryResult,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from agent_gateway.extensions_v2.business_streams import ManagedStream, wrap_stream

# Keep existing imports through southbound.client and common.client.agent_client working.
from agent_gateway.runtime.events import (
    TERMINAL_ERROR_EVENT_TYPES as TERMINAL_ERROR_EVENT_TYPES,
    is_failed_agent_chunk as is_failed_agent_chunk,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentBroadcastResult:
    """一次面向单个 AgentServer 的广播结果。"""

    target: str
    ok: bool
    response: AgentResponse | None = None
    error: str | None = None


def clone_envelope(envelope: E2AEnvelope, *, request_id: str | None = None) -> E2AEnvelope:
    """复制信封，避免并发广播共享可变字段。

    每个目标使用独立 ``request_id``，避免 AgentServer 按请求号去重时互相顶替。
    未显式指定时保留原 ID 前缀，便于按一次广播聚合日志。
    """
    cloned = deepcopy(envelope)
    if request_id:
        cloned.request_id = request_id
    elif envelope.request_id:
        cloned.request_id = f"{envelope.request_id}-{uuid.uuid4().hex[:6]}"
    else:
        cloned.request_id = uuid.uuid4().hex
    return cloned


class _SingleFlightNativeCall:
    """Share the first native invocation with every re-entrant business caller."""

    def __init__(self, operation: Callable[[Any], Awaitable[Any]]) -> None:
        self._operation = operation
        self._task: asyncio.Task[Any] | None = None
        self._waiters = 0
        self._stream_claimed = False

    async def __call__(self, value: Any) -> Any:
        task = self._task
        if task is None:
            task = asyncio.ensure_future(self._operation(value))
            task.add_done_callback(self._consume_exception)
            self._task = task
        self._waiters += 1
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            if self._waiters == 1 and not task.done():
                # Detach the task before cancelling so callers arriving during
                # cleanup start a fresh native invocation instead of joining
                # the cancelled one.
                if self._task is task:
                    self._task = None
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                except Exception:  # noqa: BLE001 - cancellation wins over native failure
                    pass
            raise
        finally:
            self._waiters -= 1
        if isinstance(result, EventStreamResult) and isinstance(result.stream, ManagedStream):
            if self._stream_claimed:
                return Rejected(
                    "CONFLICT",
                    "concurrent callers cannot share one native stream",
                )
            self._stream_claimed = True
        return result

    @staticmethod
    def _consume_exception(task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            task.exception()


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

    async def broadcast_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> list[AgentBroadcastResult]:
        """把管理类请求发给当前客户端能打到的全部 AgentServer。

        默认实现只打 ``send_request`` 的单一目标，适用于固定 WebSocket 部署。
        Runtime / Managed 客户端应覆盖此方法，枚举各自掌握的在线实例。
        """
        target = "default"
        try:
            response = await self.send_request(
                clone_envelope(envelope),
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[southbound] broadcast to %s failed method=%s error=%s",
                target,
                envelope.method,
                exc,
            )
            return [AgentBroadcastResult(target=target, ok=False, error=str(exc))]
        return [
            AgentBroadcastResult(
                target=target,
                ok=bool(getattr(response, "ok", False)),
                response=response,
            )
        ]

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

    @abstractmethod
    async def _send_request_native(
        self, envelope: E2AEnvelope, *, timeout: float | None = None,
    ) -> AgentResponse:
        """Execute a unary request after common business dispatch."""
        ...

    @abstractmethod
    def _send_request_stream_native(
        self, envelope: E2AEnvelope,
    ) -> AsyncIterator[AgentResponseChunk]:
        """Return the asynchronous iterator consumed by common stream dispatch."""
        ...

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
        if not isinstance(value.args, Mapping):
            return Rejected("INVALID_ARGUMENT", "invalid control arguments")
        if "relay_session" in value.args:
            return Rejected("FORBIDDEN", "transport resources cannot be supplied by business handlers")
        params = deepcopy(dict(value.args))
        if is_dataclass(envelope):
            current = replace(envelope, method=value.operation, params=params)
        else:
            current = copy(envelope)
            current.method = value.operation
            current.params = params
        response = await self._send_request_native(current, timeout=timeout)
        return ControlApplied({
            "ok": response.ok, "payload": response.payload, "metadata": response.metadata,
        })

    async def _execute_unary_business(
        self, envelope: E2AEnvelope, *, timeout: float | None,
    ) -> AgentResponse:
        """Run one control operation through ``gateway.southbound_control``.

        The caller decides which method reaches this boundary; every other
        unary request is sent by ``_send_request_native`` directly.
        """
        # ``ops.gateway.control`` bypasses the runtime result cache, so every
        # re-entrant caller must await the first native call instead of running
        # the control operation twice.
        native = _SingleFlightNativeCall(
            lambda value: self._execute_control_native(envelope, value, timeout=timeout),
        )

        context = BusinessContext(
            protocol=str(getattr(envelope, "channel", None) or "e2a"),
            phase="southbound_control",
            session_id=getattr(envelope, "session_id", None) or None,
        )
        params = getattr(envelope, "params", None) or {}
        result = await invoke_business(
            "gateway.southbound_control",
            # A live SSH relay belongs to the transport and is never copied
            # into the business input; only a handler may inject one.
            ControlInput(context, envelope.method,
                         deepcopy({key: item for key, item in params.items() if key != "relay_session"})),
            native,
        )
        if isinstance(result, ControlValue):
            raw = result.value
            if isinstance(raw, AgentResponse):
                return raw
            if isinstance(raw, Mapping):
                result = ControlApplied(raw)
            else:
                result = Rejected("INVALID_ARGUMENT", "unsupported control result")
        if isinstance(result, ControlApplied):
            if not isinstance(result.state, Mapping):
                result = Rejected("INVALID_ARGUMENT", "unsupported control result")
            else:
                return AgentResponse(
                    request_id=str(getattr(envelope, "request_id", None) or ""),
                    channel_id=str(getattr(envelope, "channel", None) or "web"),
                    ok=result.state.get("ok") is True, payload=result.state.get("payload"),
                    metadata=result.state.get("metadata"),
                    agent_ref=getattr(envelope, "agent_ref", None),
                )
        if not isinstance(result, Rejected):
            result = Rejected("INVALID_ARGUMENT", "unsupported control result")
        return AgentResponse(
            request_id=str(getattr(envelope, "request_id", None) or ""),
            channel_id=str(getattr(envelope, "channel", None) or "web"), ok=False,
            payload={"code": result.code, "error": result.message},
        )

    async def _execute_dispatch_native(
        self, envelope: E2AEnvelope, value: DispatchInput,
    ) -> UnaryResult | EventStreamResult | Rejected:
        if value.mode not in ("unary", "stream") or value.headers:
            return Rejected("NOT_SUPPORTED", "native dispatch cannot apply mode or header overrides")
        if value.mode == "stream" and value.method == "browser.runtime_restart":
            return Rejected("NOT_SUPPORTED", "streaming control operations are not supported")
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
        if value.method == "browser.runtime_restart":
            return UnaryResult(await self._execute_unary_business(current, timeout=value.timeout))
        return UnaryResult(await self._send_request_native(current, timeout=value.timeout))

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
        # ``ops.gateway.dispatch`` bypasses the runtime result cache, so every
        # re-entrant caller must await the first native call instead of sending
        # a second request to AgentServer.
        native = _SingleFlightNativeCall(
            lambda current: self._execute_dispatch_native(envelope, current),
        )

        result = await invoke_business(
            "gateway.southbound_dispatch", value, native,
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
        # ``ops.gateway.dispatch`` bypasses the runtime result cache, so every
        # re-entrant caller must await the first native call instead of opening
        # a second stream to AgentServer.
        native = _SingleFlightNativeCall(
            lambda current: self._execute_dispatch_native(envelope, current),
        )

        result = await invoke_business(
            "gateway.southbound_dispatch", value, native,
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


async def broadcast_agent_request(
    client: Any,
    envelope: E2AEnvelope,
    *,
    timeout: float | None = None,
) -> list[AgentBroadcastResult]:
    """调用客户端广播能力；旧客户端回退为单次 ``send_request``。"""
    broadcast = getattr(client, "broadcast_request", None)
    if callable(broadcast):
        results = await broadcast(envelope, timeout=timeout)
        return list(results or [])
    send = getattr(client, "send_request", None)
    if not callable(send):
        return []
    try:
        response = await send(clone_envelope(envelope), timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return [AgentBroadcastResult(target="default", ok=False, error=str(exc))]
    return [
        AgentBroadcastResult(
            target="default",
            ok=bool(getattr(response, "ok", False)),
            response=response,
        )
    ]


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
