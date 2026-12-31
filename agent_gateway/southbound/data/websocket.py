# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""WebSocket connection, request multiplexing and wire transport."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import ssl
from collections.abc import Awaitable, Callable, Mapping
from contextlib import aclosing, asynccontextmanager, nullcontext
from dataclasses import asdict, replace
from time import monotonic
from typing import Any, AsyncIterator, NamedTuple
from urllib.parse import urlsplit

from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.constants import E2A_WIRE_SERVER_PUSH_KEY
from e2a.models import E2AEnvelope
from e2a.wire_codec import (
    parse_agent_server_wire_chunk,
    parse_agent_server_wire_unary,
)
from websockets.exceptions import ConnectionClosed, PayloadTooBig

from agent_gateway.common.moa_config import redact_moa_credentials
from agent_gateway.common.ws_diagnostics import (
    describe_ws_exception,
    describe_ws_peer,
    format_ws_diagnostics,
)
from agent_gateway.common import ws_limits
from agent_gateway.config.websocket import websocket_limits
from agent_gateway.runtime.events import TERMINAL_ERROR_EVENT_TYPES, is_failed_agent_chunk
from agent_gateway.southbound.data.constants import AGENT_REQUEST_TIMEOUT_SECONDS, CANCELLED_RID_TTL_SECONDS
from agent_gateway.telemetry import (
    AgentDeliveryTrace,
    bind_agent_request_trace,
    bind_request_trace,
    current_request_trace,
    get_message_trace,
    inject_request_headers,
    inject_request_trace,
    trace_operation,
)

# Preserve the legacy agent_client export; connection limits come from configuration.
AGENT_WS_MAX_MESSAGE_BYTES = ws_limits.AGENT_WS_MAX_MESSAGE_BYTES
logger = logging.getLogger(__name__)
_STREAM_TRAILING_MESSAGE_GRACE_SECONDS = 0.7
_UNARY_REQUEST_TIMEOUT_SECONDS = AGENT_REQUEST_TIMEOUT_SECONDS


def _is_inactive_trace(trace: object | None) -> bool:
    """Whether a trace is absent or already finished."""
    return trace is None or trace.finished


class AgentServerUnaryTimeout(RuntimeError):
    """非流式请求等待 AgentServer 响应超时。

    继承 ``RuntimeError`` 以保持向后兼容：调用方此前依赖 ``RuntimeError`` 与
    "AgentServer 非流式请求超时" 文案。作为独立类型后，cron 等显式传入
    ``timeout`` 的调用方能精确捕获并执行自身的超时收尾（如 cancel 后端
    会话），而不是被写死的内层 600s 截断成裸 ``RuntimeError``、跳过收尾。
    """

    def __init__(self, request_id: str, timeout: float) -> None:
        super().__init__(
            f"AgentServer 非流式请求超时 (request_id={request_id}, timeout={timeout}s)"
        )
        self.request_id = request_id
        self.timeout = timeout


class DuplicateRequestIdError(RuntimeError):
    """同一连接上 request_id 撞号，第二个请求被拒绝注册响应队列。

    该拒绝发生在**发送之前**：请求尚未写入 WebSocket，AgentServer 侧没有任何
    副作用，因此调用方换一个新 request_id 重试是安全的。保留 RuntimeError 继承
    关系，避免破坏既有 ``except RuntimeError`` 的调用方。
    """

    def __init__(self, request_id: str) -> None:
        super().__init__(
            f"WebSocketConnection: duplicate in-flight request_id={request_id!r}; "
            "refusing to register queue (would mis-route responses, e.g. stream chunks to unary waiters)."
        )
        self.request_id = request_id


class _ReceiverFailure:
    def __init__(self, exc: BaseException) -> None:
        self.exc = exc


class RequestNotSentError(RuntimeError):
    """The connection was retired before the request could be written."""


class _RequestTransport(NamedTuple):
    """State needed to consume a registered request's responses."""

    rid: str
    queue: asyncio.Queue
    delivery: AgentDeliveryTrace
    timeout: float  # 非流式等待上限；流式路径不使用。


def _wire_request_id_key(request_id: Any) -> str:
    """与 AgentServer 回包 ``request_id`` 对齐：统一为 str，避免 JSON 数字/字符串导致队列键不一致。"""
    if request_id is None:
        return ""
    return str(request_id)


def _to_json(data: Any) -> str:
    """将任意对象序列化为日志友好的 JSON 字符串."""
    data = redact_moa_credentials(data)
    try:
        return json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return repr(data)


def _build_ws_origin(uri: str) -> str | None:
    """将 ws/wss URI 转为标准浏览器 Origin。"""
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return None

    if not parsed.netloc:
        return None

    scheme = "https" if parsed.scheme == "wss" else "http"
    return f"{scheme}://{parsed.netloc}"


def _e2a_to_wire(envelope: E2AEnvelope) -> dict[str, Any]:
    """E2AEnvelope → WebSocket JSON（与 AgentServer from_dict 对齐）。"""
    return envelope.to_dict()


class WebSocketConnection:
    """
    基于 websockets 的 AgentServer WebSocket 客户端实现。

    协议约定：
    - 发送：JSON 对象为 E2AEnvelope.to_dict()（含 protocol_version、method、channel、params、is_stream 等）。
    - 接收（非流式）：一条 **E2AResponse** 线 JSON（或过渡期 legacy AgentResponse 形），解析为 AgentResponse。
    - 接收（流式）：多条 E2AResponse 线 JSON（或 legacy chunk），解析为 AgentResponseChunk。
    """

    def __init__(
        self,
        *,
        ping_interval: float | None = 30.0,
        ping_timeout: float | None = 300.0,
        ssl_context: ssl.SSLContext | None = None,
        inject_handshake_trace: Callable[[dict[str, str]], dict[str, str]] = inject_request_headers,
    ) -> None:
        self._uri: str | None = None
        self._ssl_context = ssl_context
        self._inject_handshake_trace = inject_handshake_trace
        self._extra_headers: dict[str, str] = {}
        self._ws: Any = None
        self._lock = asyncio.Lock()
        self._reconnect_lock = asyncio.Lock()
        self._reconnect_enabled = False
        self._ping_interval = ping_interval
        self._ping_timeout = ping_timeout
        self._server_ready: bool = False
        self._agent_ready: bool = False
        self._readiness_state: str | None = None
        # 消息分发机制：根据 request_id 路由到对应队列
        self._message_queues: dict[str, asyncio.Queue] = {}
        self._queue_lock = asyncio.Lock()  # 保护队列操作的锁
        self._cancelled_request_ids: dict[str, asyncio.TimerHandle] = {}
        self._receiver_task: asyncio.Task | None = None
        self._running = False
        self._connection_generation = 0
        self._last_disconnect_generation = 0
        # AgentServer send_push：旁路投递，勿进入与 request_id 绑定的 RPC 等待队列
        self._on_server_push: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._server_push_tails: dict[str, asyncio.Task] = {}
        self._server_push_tasks: set[asyncio.Task[None]] = set()
        # receiver 致命错误（连接断开 / ping 超时 / 发送失败）后的断连通知回调
        self._on_disconnect: Callable[[BaseException], Awaitable[None]] | None = None
        self._disconnect_tasks: set[asyncio.Task[None]] = set()

    runtime_state_handler: Callable[[dict[str, Any], bool], None] | None = None
    admit_request: Callable[[], bool] | None = None

    def set_server_push_handler(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]] | None
    ) -> None:
        """注册 Agent 主动推送处理回调（metadata 含 ``E2A_WIRE_SERVER_PUSH_KEY`` 的帧）。"""
        self._on_server_push = handler

    def set_disconnect_handler(
        self, handler: Callable[[BaseException], Awaitable[None]] | None
    ) -> None:
        """注册南向断连通知回调（参数为触发 ``_stop_receiver_after_fatal_error`` 的异常）。

        receiver 捕获 ConnectionClosed / PayloadTooBig，或发送路径捕获
        ConnectionClosed / OSError 后每代只触发一次；正常 ``disconnect()``（取消
        receiver 任务）不触发。回调由连接持有，异常被吞掉记日志，不影响
        receiver / 发送路径；``disconnect()`` 返回前会等待已派发的回调完成。
        """
        self._on_disconnect = handler

    def _diagnostic_state(self, ws: Any | None = None) -> dict[str, Any]:
        target_ws = self._ws if ws is None else ws
        return {
            "uri": self._uri,
            "running": self._running,
            "server_ready": self._server_ready,
            "agent_ready": self._agent_ready,
            "readiness": self._readiness_state,
            "pending_requests": len(self._message_queues),
            "cancelled_requests": len(self._cancelled_request_ids),
            "ping_interval": self._ping_interval,
            "ping_timeout": self._ping_timeout,
            **describe_ws_peer(target_ws),
        }

    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        """默认 WebSocket client 不处理服务端配置缓存，留给扩展 client 自行实现."""
        return None

    @property
    def socket_connected(self) -> bool:
        return self._ws is not None

    @property
    def server_ready(self) -> bool:
        """Front transport is connected. Does not mean Agent Runtime can execute."""
        return self._server_ready

    @property
    def can_reconnect(self) -> bool:
        """Whether a request can restore the configured transport."""
        return bool(self._uri) and (
            self._reconnect_lock.locked()
            or (self._reconnect_enabled and self._ws is None)
        )

    @property
    def agent_ready(self) -> bool:
        """Agent Runtime can execute. False while warming or failed."""
        return self._agent_ready

    def _apply_connection_ack(self, data: dict[str, Any]) -> None:
        payload = data.get("payload")
        if not isinstance(payload, dict):
            payload = data.get("params") if isinstance(data.get("params"), dict) else {}
        status = str(payload.get("status") or "").strip().lower()
        readiness = payload.get("readiness")
        self._readiness_state = str(readiness) if isinstance(readiness, str) else None
        # Any ack means Front transport is up. FAILED/DRAINING describe Runtime,
        # not the socket; e2a_proxy must still reach Front control RPCs.
        self._server_ready = True
        self._agent_ready = self._is_runtime_ready(self._readiness_state)
        logger.info(
            "[WebSocketConnection] 收到 connection.ack status=%s readiness=%s "
            "server_ready=%s agent_ready=%s",
            status or "ready",
            self._readiness_state,
            self._server_ready,
            self._agent_ready,
        )

        if self.runtime_state_handler is not None:
            self._apply_runtime_state(payload, snapshot=True)

    def _is_runtime_ready(self, state: str | None) -> bool:
        return state in {"AGENT_READY", "DEGRADED"} or (
            self.runtime_state_handler is not None and state == "ready"
        )

    def _apply_runtime_state(self, payload: dict[str, Any], *, snapshot: bool = False) -> None:
        runtime_state = payload.get("runtime_state")
        if isinstance(runtime_state, str):
            self._readiness_state = runtime_state
            self._agent_ready = self._is_runtime_ready(runtime_state)
        if payload.get("instance_state") == "terminal_failed":
            self._agent_ready = False
        if self.runtime_state_handler is not None:
            self.runtime_state_handler(payload, snapshot)

    async def connect(
        self,
        uri: str,
        extra_headers: Mapping[str, str] | None = None,
    ) -> None:
        with trace_operation("gw.agent.ws.connect") as operation:
            # Initial connection and its startup retries own connection setup until
            # one attempt finishes. Proxy requests must not start another attempt.
            self._reconnect_enabled = False
            if self._ws is not None:
                await self.disconnect()
            logger.debug("[WebSocketConnection] 正在连接: %s", uri)
            self._uri = uri
            self._server_ready = False
            self._agent_ready = False
            self._readiness_state = None
            origin = _build_ws_origin(uri)
            connect_kwargs: dict[str, Any] = {
                "origin": origin,
                "ping_interval": self._ping_interval,
                "ping_timeout": self._ping_timeout,
                "close_timeout": 5.0,
                "max_size": websocket_limits().agent_max_message_bytes,
            }
            if self._ssl_context is not None:
                if urlsplit(uri).scheme != "wss":
                    raise ValueError("AgentServer WebSocket TLS requires a wss:// URL")
                connect_kwargs["ssl"] = self._ssl_context
            cleaned_headers = {
                str(key): str(value)
                for key, value in dict(extra_headers or {}).items()
                if str(value).strip()
            }
            # 内部通道身份（连接级，P1 修正）：握手头部绑定共享密钥，供
            # AgentServer 侧的 gateway 专有 action（如 command.mcp 的
            # oauth_callback）做连接级放行——载荷字段（channel_id）可被任
            # 意客户端伪造，不能作权限判据。
            internal_token = os.getenv("JIUWENSWARM_GATEWAY_INTERNAL_TOKEN", "").strip()
            if internal_token:
                cleaned_headers["X-Jiuwen-Gateway-Internal"] = internal_token
            # Retain authentication and business headers without an expired SDK trace.
            # Background reconnects may have an unsampled context even with tracing off.
            active = current_request_trace()
            sdk_trace_hex = "" if _is_inactive_trace(active) else active.trace_id
            if sdk_trace_hex:
                self._extra_headers = {}
                for key, value in cleaned_headers.items():
                    lower_key = key.lower()
                    if lower_key in {"traceparent", "tracestate"}:
                        continue
                    if lower_key == "x-trace-id" and value.replace("-", "").lower() == sdk_trace_hex:
                        continue
                    self._extra_headers[key] = value
            else:
                self._extra_headers = cleaned_headers
            # Inject for this handshake only. A retry may have a different owner.
            cleaned_headers = self._inject_handshake_trace(cleaned_headers)
            try:
                from websockets.legacy.client import connect as legacy_connect
                connect_fn = legacy_connect
                if cleaned_headers:
                    connect_kwargs["extra_headers"] = list(cleaned_headers.items())
            except ImportError:
                import websockets
                connect_fn = websockets.connect
                if cleaned_headers:
                    connect_kwargs["additional_headers"] = cleaned_headers
            generation = self._connection_generation
            ws = await connect_fn(uri, **connect_kwargs)
            if generation != self._connection_generation:
                # disconnect() could not close a socket still owned by the dialer.
                await self._close_socket(ws)
                raise RequestNotSentError("AgentServer WebSocket retired during handshake")
            self._ws = ws
            logger.info("[WebSocketConnection] 已连接: %s", uri)

            # 读取 AgentServer 的 connection.ack 事件
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                logger.debug("[WebSocketConnection] connect 首帧(raw): %s", raw)
                data = json.loads(raw)
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug("[WebSocketConnection] connect 首帧(parsed): %s", _to_json(data))
                if data.get("type") == "event" and data.get("event") == "connection.ack":
                    if generation == self._connection_generation:
                        self._apply_connection_ack(data)
                else:
                    if operation is not None:
                        operation.record_outcome("incomplete", reason="connection_ack_missing")
                    logger.warning(
                        "[WebSocketConnection] 首帧非 connection.ack: %s",
                        data.get("type"),
                    )
            except asyncio.TimeoutError:
                if operation is not None:
                    operation.record_outcome("timeout", reason="connection_ack_timeout")
                logger.warning("[WebSocketConnection] 等待 connection.ack 超时")
            except Exception as e:
                if operation is not None:
                    operation.record_outcome("failed", reason="connection_ack_failed")
                logger.warning("[WebSocketConnection] 读取 connection.ack 失败: %s", e)

            # 启动消息接收和分发任务
            if generation != self._connection_generation:
                # Transport failure drops the reference without closing the handshake socket.
                if self._last_disconnect_generation <= generation:
                    await self._close_socket(ws)
                raise RequestNotSentError("AgentServer WebSocket retired during handshake")
            self._running = True
            with (bind_request_trace(None) if current_request_trace() is not None else nullcontext()):
                self._receiver_task = asyncio.create_task(self._message_receiver_loop(self._connection_generation))
            self._reconnect_enabled = True
            logger.info("[WebSocketConnection] 消息接收任务已启动")

    async def _message_receiver_loop(self, generation: int) -> None:
        """后台任务：从 WebSocket 接收消息并根据 request_id 分发到对应队列."""
        try:
            while self._running and self._ws is not None and generation == self._connection_generation:
                try:
                    raw = await self._ws.recv()
                    if generation != self._connection_generation:
                        break
                    data = json.loads(raw)
                    # 迟到的 connection.ack（connect 等待首帧 5s 超时后才到达）：
                    # 补置就绪状态。connect 只 recv 一次首帧，超时后该 ack 只能由
                    # 接收循环收到；若不补置，server_ready 永久为 False，会令
                    # e2a_proxy 等依赖 server_ready 的入口（如 Web session.list）
                    # 永久返回 SERVICE_UNAVAILABLE，即使连接实际已建立。
                    if data.get("type") == "event" and data.get("event") == "connection.ack":
                        self._apply_connection_ack(data)
                        continue
                    if (self.runtime_state_handler is not None and data.get("type") in (None, "event")
                            and data.get("event") == "runtime.state"):
                        payload = data.get("payload")
                        if isinstance(payload, dict):
                            self._apply_runtime_state(payload)
                        continue
                    meta = data.get("metadata")
                    if isinstance(meta, dict) and meta.get(E2A_WIRE_SERVER_PUSH_KEY):
                        if self._on_server_push is not None:
                            # Push callbacks may await I/O. Independent tasks can
                            # overtake each other, putting a delta after its final.
                            self._schedule_server_push(data)
                        else:
                            logger.warning(
                                "[WebSocketConnection] 收到 server_push 但未注册 handler，已丢弃: "
                                "request_id=%s",
                                data.get("request_id"),
                            )
                        continue
                    request_id = _wire_request_id_key(data.get("request_id"))

                    # 使用锁保护队列访问，避免竞态条件
                    async with self._queue_lock:
                        if generation != self._connection_generation:
                            break
                        # 已取消请求的迟到帧：静默丢弃。
                        # 不放宽为"rid 已有新 queue 就放行"——弃单（超时/取消）后旧请求
                        # 的迟到响应可能晚于新请求注册到达，放行会串进新请求的 queue，
                        # 导致新请求拿到错误响应（响应串线，比超时更危险）。
                        # 该 2s 丢弃窗口只针对弃单残余；unary 正常完成后不再立此标记
                        # （见 _drain_and_remove_queue），复用同 rid 的新请求不受影响。
                        if request_id in self._cancelled_request_ids:
                            if request_id in self._message_queues:
                                # 墓碑窗口内复用了同 rid：新等待者的响应正在被丢弃，
                                # 它必将超时——提升为 warning，让这类吞没可观测。
                                logger.warning(
                                    "[WebSocketConnection] 已取消 request_id 被新请求复用，"
                                    "新请求的响应被丢弃（等待方将超时）: request_id=%s",
                                    request_id,
                                )
                            else:
                                logger.debug(
                                    "[WebSocketConnection] 收到已取消请求的残余消息，已丢弃: request_id=%s",
                                    request_id
                                )
                            continue

                        if request_id and request_id in self._message_queues:
                            await self._message_queues[request_id].put(data)
                        else:
                            # 没有对应的队列（非预期情况）——可能是 E2A 编解码导致
                            # request_id 不匹配，此时 send_request 会等满自身超时
                            # （默认 600s，或调用方透传的 timeout）。
                            # 提升为 warning 让问题可见，便于排查"到点没推送"类故障。
                            logger.warning(
                                "[WebSocketConnection] 收到无目标队列的消息（等待方将超时）: request_id=%s",
                                request_id
                            )
                except asyncio.CancelledError:
                    break
                except (PayloadTooBig, ConnectionClosed) as e:
                    if generation != self._connection_generation:
                        break
                    detail = format_ws_diagnostics(self._diagnostic_state(), describe_ws_exception(e))
                    if isinstance(e, PayloadTooBig):
                        logger.error("[WebSocketConnection] AgentServer 消息超过 WebSocket 限制: %s", detail)
                    else:
                        logger.info("[WebSocketConnection] AgentServer WebSocket 已关闭: %s", detail)
                    await self._stop_receiver_after_fatal_error(e, generation)
                    break
                except Exception as e:
                    logger.exception(
                        "[WebSocketConnection] 消息接收循环异常: %s",
                        format_ws_diagnostics(
                            self._diagnostic_state(),
                            describe_ws_exception(e),
                        ),
                    )
                    await asyncio.sleep(0.1)  # 避免快速循环
        finally:
            logger.info("[WebSocketConnection] 消息接收任务已停止")

    def _schedule_server_push(self, data: dict[str, Any]) -> None:
        """Keep one turn's push frames ordered without blocking other turns."""
        request_id = _wire_request_id_key(data.get("request_id"))
        body = data.get("body")
        turn_id = body.get("turn_request_id") if isinstance(body, dict) else None
        if isinstance(body, dict) and not (isinstance(turn_id, str) and turn_id.strip()):
            payload = body.get("delta")
            if not isinstance(payload, dict):
                payload = body.get("result")
            if not isinstance(payload, dict):
                payload = body.get("details")
            turn_id = payload.get("turn_request_id") if isinstance(payload, dict) else None
        # Interaction frames may use their own wire request_id inside a turn.
        order_key = (
            f"turn:{turn_id.strip()}" if isinstance(turn_id, str) and turn_id.strip()
            else f"request:{request_id}"
        )
        previous = self._server_push_tails.get(order_key)
        handler = self._on_server_push

        async def deliver() -> None:
            try:
                if previous is not None and not previous.done():
                    # Ordering needs completion only. Cancellation belongs to each delivery.
                    await asyncio.wait((previous,))
                if handler is not None:
                    await handler(data)
            except Exception:
                logger.exception(
                    "[WebSocketConnection] server_push 处理失败: request_id=%s",
                    request_id,
                )
            finally:
                if self._server_push_tails.get(order_key) is asyncio.current_task():
                    self._server_push_tails.pop(order_key, None)

        task = asyncio.create_task(deliver())
        self._server_push_tails[order_key] = task
        self._server_push_tasks.add(task)
        task.add_done_callback(self._server_push_tasks.discard)

    async def _stop_receiver_after_fatal_error(self, exc: BaseException, generation: int) -> None:
        async with self._queue_lock:
            # Both sides can observe the same loss, even after a new socket is ready.
            if generation != self._connection_generation:
                return
            detail = format_ws_diagnostics(
                self._diagnostic_state(),
                describe_ws_exception(exc),
            )
            self._running = False
            self._connection_generation += 1
            self._server_ready = False
            self._agent_ready = False
            self._readiness_state = None
            self._ws = None
            failure = _ReceiverFailure(exc)
            for queue in self._message_queues.values():
                queue.put_nowait(failure)
        logger.info("[WebSocketConnection] 接收任务已停止并通知等待队列: %s", detail)
        self._fire_disconnect_handler(exc)

    def _fire_disconnect_handler(self, exc: BaseException) -> None:
        """派发断连通知回调：fire-and-forget，不阻塞 receiver / 发送路径。"""
        handler = self._on_disconnect
        if handler is None:
            return

        async def _run() -> None:
            try:
                await handler(exc)
            except Exception:
                logger.warning(
                    "[WebSocketConnection] 断连回调执行失败",
                    exc_info=True,
                )

        try:
            task = asyncio.create_task(_run())
        except RuntimeError:
            # 无运行中的事件循环（同步关停路径）：无处派发，静默放弃
            logger.warning(
                "[WebSocketConnection] 断连回调无处派发（无运行中的事件循环）: %s",
                type(exc).__name__,
            )
            return
        self._disconnect_tasks.add(task)
        task.add_done_callback(self._disconnect_tasks.discard)

    async def disconnect(self) -> None:
        self._connection_generation += 1
        self._last_disconnect_generation = self._connection_generation
        await self._clear_connection()

    async def _clear_connection(self) -> None:
        # 停止接收任务
        self._running = False
        ws = self._ws
        self._ws = None
        self._uri = None
        self._reconnect_enabled = False
        self._extra_headers = {}
        self._server_ready = False
        self._agent_ready = False
        self._readiness_state = None
        if self._receiver_task and not self._receiver_task.done():
            self._receiver_task.cancel()
            try:
                await self._receiver_task
            except asyncio.CancelledError:
                pass
            self._receiver_task = None

        # 清理所有队列
        async with self._queue_lock:
            for queue in self._message_queues.values():
                queue.put_nowait(_ReceiverFailure(RuntimeError("connection disconnected")))
            self._message_queues.clear()
        await self._clear_push_tasks()
        for expiry in self._cancelled_request_ids.values():
            expiry.cancel()
        self._cancelled_request_ids.clear()

        if ws is not None:
            await self._close_socket(ws)
        await self._drain_disconnect_tasks()
        logger.info("[WebSocketConnection] 已断开")

    async def _close_socket(self, ws: Any) -> None:
        try:
            await ws.close()
        except Exception as e:
            logger.warning(
                "关闭 AgentServer WebSocket 时异常: %s",
                format_ws_diagnostics(
                    self._diagnostic_state(),
                    describe_ws_exception(e),
                ),
            )

    async def _drain_disconnect_tasks(self) -> None:
        current = asyncio.current_task()
        while True:
            # gather() can finish inline before a completed task's discard callback runs.
            tasks = [
                task
                for task in self._disconnect_tasks
                if task is not current and not task.done()
            ]
            if not tasks:
                return
            await asyncio.shield(
                asyncio.gather(*tasks, return_exceptions=True)
            )

    async def _clear_push_tasks(self) -> None:
        # A queued tail may not have started yet. It cannot own earlier deliveries.
        current = asyncio.current_task()
        tasks = [task for task in self._server_push_tasks if task is not current]
        self._server_push_tails.clear()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop_push(self) -> None:
        self._on_server_push = None
        await self._clear_push_tasks()

    def _ensure_connected(self) -> None:
        if self._ws is None:
            raise RuntimeError("未连接 AgentServer，请先调用 connect(uri)")

    def _check_request_connection(self, generation: int) -> None:
        if self.admit_request is not None and not self.admit_request():
            raise RequestNotSentError("AgentServer unavailable during lifecycle recovery")
        if self._ws is None or generation != self._connection_generation:
            raise RequestNotSentError("AgentServer WebSocket connection closed before send")

    async def _ensure_connected_for_request(self) -> None:
        # A reconnect publishes the socket before its acknowledgement arrives.
        # Other requests must wait until that attempt has finished.
        if self._ws is not None and not self._reconnect_lock.locked():
            return
        generation = self._connection_generation
        async with self._reconnect_lock:
            if generation != self._connection_generation:
                raise RequestNotSentError("AgentServer WebSocket retired while waiting for reconnect")
            if self.admit_request is not None and not self.admit_request():
                raise RequestNotSentError("AgentServer unavailable during lifecycle recovery")
            if self._ws is not None:
                return
            uri = self._uri
            if not uri:
                raise RuntimeError("未连接 AgentServer，请先调用 connect(uri)")
            headers = dict(self._extra_headers)
            reconnect_enabled = self._reconnect_enabled
            logger.info(
                "[WebSocketConnection] WebSocket 已断开，准备按需重连: %s",
                format_ws_diagnostics(self._diagnostic_state(), uri=uri),
            )
            try:
                await self.connect(uri, extra_headers=headers)
            except (Exception, asyncio.CancelledError):
                # A late transport error retires the handshake, not its configuration.
                try:
                    if generation == self._connection_generation:
                        await self._clear_connection()
                finally:
                    if self._last_disconnect_generation <= generation and self._ws is None:
                        self._uri = uri
                        self._extra_headers = headers
                        self._reconnect_enabled = reconnect_enabled
                raise

    async def _send_wire_payload(self, payload: dict[str, Any]) -> None:
        ws = self._ws
        generation = self._connection_generation
        if ws is None:
            raise RuntimeError("未连接 AgentServer，请先调用 connect(uri)")
        try:
            await ws.send(json.dumps(payload, ensure_ascii=False))
        except (ConnectionClosed, OSError) as exc:
            logger.warning(
                "[WebSocketConnection] AgentServer WebSocket 发送失败: %s",
                format_ws_diagnostics(
                    self._diagnostic_state(ws),
                    describe_ws_exception(exc),
                    request_id=_wire_request_id_key(payload.get("request_id")),
                    channel=payload.get("channel"),
                    method=payload.get("method"),
                ),
            )
            await self._stop_receiver_after_fatal_error(exc, generation)
            raise RuntimeError("AgentServer WebSocket connection closed") from exc

    async def send_request(
        self, envelope: E2AEnvelope, *, timeout: float | None = None,
    ) -> AgentResponse:
        with bind_agent_request_trace(envelope):
            return await self._send_request_scoped(envelope, timeout=timeout)

    @asynccontextmanager
    async def _request_exchange(
        self,
        envelope: E2AEnvelope,
        *,
        is_stream: bool,
        timeout: float | None = None,
    ) -> AsyncIterator[_RequestTransport]:
        """Own the queue and delivery span for one connection generation."""
        await self._ensure_connected_for_request()
        generation = self._connection_generation
        self._check_request_connection(generation)
        envelope.is_stream = is_stream
        rid = _wire_request_id_key(envelope.request_id)
        # 调用方可显式覆盖等待上限（如 cron 任务的 timeout_seconds）；未指定时
        # 回退到客户端默认 600s。这样任务自身的超时真正生效，而非被内层默认值
        # 提前截断成裸 RuntimeError、跳过调用方的超时收尾（cancel 后端会话等）。
        # 与重构前一致：在登记响应队列之前换算，非法 timeout 不会留下已登记的队列。
        effective_timeout = float(timeout) if timeout is not None else _UNARY_REQUEST_TIMEOUT_SECONDS
        sid = str(envelope.session_id or "")
        logger.debug(
            "[E2A][out] request_id=%s channel=%s method=%s session_id=%s is_stream=%s",
            rid,
            envelope.channel,
            envelope.method,
            sid,
            is_stream,
            extra={"session_id": sid} if sid else {},
        )
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug(
                "[WebSocketConnection] 发送请求(is_stream=%s) E2A: %s", is_stream, _to_json(envelope.to_dict())
            )

        if rid in self._message_queues:
            raise DuplicateRequestIdError(rid)

        delivery = AgentDeliveryTrace.start(envelope)
        queue: asyncio.Queue = asyncio.Queue()
        self._message_queues[rid] = queue
        mark_cancelled = True
        try:
            await self._write_traced_wire_envelope(generation, envelope, delivery)
            yield _RequestTransport(rid, queue, delivery, effective_timeout)
            # Only a consumed unary reply permits immediate request_id reuse (#4940).
            # Streams may still receive late frames after their completion marker.
            mark_cancelled = is_stream
        except (asyncio.CancelledError, GeneratorExit):
            if not delivery.finished:
                delivery.event("response.failed", {"reason": "cancelled"})
                delivery.record_failure("cancelled", "cancelled")
            raise
        except Exception as exc:
            delivery.event("response.failed", {"error_type": type(exc).__name__})
            timeout_error = isinstance(exc, (AgentServerUnaryTimeout, asyncio.TimeoutError))
            delivery.record_failure("timeout" if timeout_error else "failed", type(exc).__name__)
            raise
        finally:
            delivery.finish()
            await self._drain_and_remove_queue(rid, mark_cancelled=mark_cancelled, expected_queue=queue)

    async def _send_request_scoped(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        # 非流式 API 必须与 AgentServer 的 unary 路径一致；忽略信封上误带的 is_stream=True。
        async with self._request_exchange(envelope, is_stream=False, timeout=timeout) as transport:
            delivery = transport.delivery
            if delivery.client is not None:
                delivery.client.set_attribute("response_wait_timeout_ms", round(transport.timeout * 1000, 3))
            response_started = monotonic()
            try:
                data = await asyncio.wait_for(transport.queue.get(), timeout=transport.timeout)
                if isinstance(data, _ReceiverFailure):
                    raise RuntimeError("AgentServer WebSocket connection closed") from data.exc
            except asyncio.TimeoutError as e:
                logger.warning(
                    "[WebSocketConnection] 非流式请求超时: request_id=%s timeout=%ss",
                    transport.rid,
                    transport.timeout,
                )
                raise AgentServerUnaryTimeout(transport.rid, transport.timeout) from e
            delivery.event("response.first", {
                "response_wait_ms": round((monotonic() - response_started) * 1000, 3),
            })
            resp = parse_agent_server_wire_unary(data)
            delivery.event("response.received", {
                "outcome": "success" if resp.ok else "failed",
                "response_wait_ms": round((monotonic() - response_started) * 1000, 3),
            })
            if not resp.ok:
                delivery.record_failure("failed", "agent_response")
            return resp

    async def _write_traced_wire_envelope(
        self, generation: int, wire_envelope: E2AEnvelope, delivery: AgentDeliveryTrace
    ) -> None:
        if delivery.owner is not None:
            wire_envelope = replace(wire_envelope, channel_context=dict(wire_envelope.channel_context or {}))
            inject_request_trace(wire_envelope, operation=delivery.client or delivery.owner)

        lock_started = monotonic()
        send_started = None
        send_outcome = "failed"
        lock_wait_ms = 0.0
        try:
            async with self._lock:
                self._check_request_connection(generation)
                lock_wait_ms = (monotonic() - lock_started) * 1000
                payload = _e2a_to_wire(wire_envelope)
                if logger.isEnabledFor(logging.DEBUG):
                    logger.debug(
                        "[WebSocketConnection] 发送请求(is_stream=%s) payload: %s",
                        wire_envelope.is_stream,
                        _to_json(payload),
                    )
                send_started = monotonic()
                await self._send_wire_payload(payload)
                send_outcome = "written"
        finally:
            if delivery.owner is not None:
                event_name = "send.returned" if send_outcome == "written" else "send.failed"
                recorded_lock_wait = (
                    round((monotonic() - lock_started) * 1000, 3)
                    if send_started is None
                    else round(lock_wait_ms, 3)
                )
                recorded_send_ms = (0.0 if send_started is None else round((monotonic() - send_started) * 1000, 3))
                delivery.event(
                    event_name,
                    {
                        "outcome": send_outcome,
                        "lock_wait_ms": recorded_lock_wait,
                        "send_ms": recorded_send_ms,
                    },
                )

    async def send_request_stream(self, envelope: E2AEnvelope) -> AsyncIterator[AgentResponseChunk]:
        # Preserve the original flow when no tracing operation is associated.
        current = current_request_trace()
        attached = get_message_trace(envelope)
        if _is_inactive_trace(current) and _is_inactive_trace(attached):
            async with aclosing(self._send_request_stream_scoped(envelope)) as stream:
                async for chunk in stream:
                    yield chunk
            return
        # Run the scope in its own task so yielding does not leak its context to the caller.
        queue: asyncio.Queue = asyncio.Queue(maxsize=1)
        consumed = asyncio.Event()

        async def produce() -> None:
            try:
                with bind_agent_request_trace(envelope):
                    async with aclosing(self._send_request_stream_scoped(envelope)) as stream:
                        async for chunk in stream:
                            await queue.put(("chunk", chunk))
                            await consumed.wait()
                            consumed.clear()
            except asyncio.CancelledError as exc:
                if asyncio.current_task().cancelling():
                    raise
                await queue.put(("error", exc))
            except Exception as exc:
                await queue.put(("error", exc))
            else:
                await queue.put(("done", None))

        task = asyncio.create_task(produce())
        try:
            while True:
                kind, value = await queue.get()
                if kind == "done":
                    break
                if kind == "error":
                    raise value
                yield value
                consumed.set()
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _send_request_stream_scoped(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        async with self._request_exchange(envelope, is_stream=True) as transport:
            delivery = transport.delivery
            queue = transport.queue
            response_started = monotonic()
            # 从队列中接收流式响应
            chunk_count = 0
            saw_complete = False
            while True:
                if saw_complete:
                    try:
                        data = await asyncio.wait_for(
                            queue.get(),
                            timeout=_STREAM_TRAILING_MESSAGE_GRACE_SECONDS,
                        )
                    except asyncio.TimeoutError:
                        break
                else:
                    data = await queue.get()
                if isinstance(data, _ReceiverFailure):
                    raise RuntimeError("AgentServer WebSocket connection closed") from data.exc
                if chunk_count == 0:
                    delivery.event("response.first", {
                        "response_wait_ms": round((monotonic() - response_started) * 1000, 3),
                    })
                chunk = parse_agent_server_wire_chunk(data)
                chunk_count += 1
                failed = delivery.owner is not None and not saw_complete and is_failed_agent_chunk(chunk)
                if failed:
                    payload = getattr(chunk, "payload", None)
                    event = payload.get("event_type") if isinstance(payload, dict) else None
                    error_type = event if isinstance(event, str) and event in TERMINAL_ERROR_EVENT_TYPES else ""
                    delivery.record_failure("failed", "agent_response", error_type=error_type)
                if chunk_count == 1:
                    delivery.event("response.received", {
                        "outcome": "failed" if failed else "success",
                        "response_wait_ms": round((monotonic() - response_started) * 1000, 3),
                    })
                if chunk_count <= 3:
                    _pl = getattr(chunk, "payload", None) or {}
                    _et = _pl.get("event_type", "") if isinstance(_pl, dict) else ""
                    logger.debug(
                        "[WebSocketConnection] stream chunk received:"
                        " request_id=%s seq=%s event_type=%s",
                        transport.rid, chunk_count, _et,
                    )
                if chunk.is_complete and not saw_complete:
                    # Finish before yielding: the consumer may close or pause at
                    # this frame. Continue the protocol's trailing-frame window.
                    saw_complete = True
                    delivery.finish()
                yield chunk

    async def _drain_and_remove_queue(
        self, rid: str, *, mark_cancelled: bool = True,
        expected_queue: asyncio.Queue | None = None,
    ) -> None:
        """清空队列中的残余消息并移除队列，弃单路径同时标记 request_id 为已取消.

        Args:
            mark_cancelled: 是否将 rid 加入 ``_cancelled_request_ids``。unary
                请求正常送达时传 False——响应已被消费且协议上不会再有该 rid
                的后续帧，立标记会让 2s 窗口内复用同 rid 的新请求丢响应
                （#4940）。超时/取消/流式结束等仍可能收到迟到帧的路径保持
                True，由接收循环丢弃残余，避免串进复用同 rid 的新等待者。

        标记为已取消后，后续到达的残余消息会被 _message_receiver_loop 丢弃。
        使用锁保护，确保操作的原子性。
        """
        async with self._queue_lock:
            queue = self._message_queues.get(rid)
            if queue is None or (expected_queue is not None and queue is not expected_queue):
                return
            # 同一窗口只登记一次，避免重复弃单的旧回调清掉下一轮标记。
            if mark_cancelled and rid not in self._cancelled_request_ids:
                self._cancelled_request_ids[rid] = asyncio.get_running_loop().call_later(
                    CANCELLED_RID_TTL_SECONDS, self._expire_cancelled_request_id, rid,
                )
            del self._message_queues[rid]
            # 清空队列中的残余消息（非阻塞）
            drained_count = 0
            while True:
                try:
                    queue.get_nowait()
                    drained_count += 1
                except asyncio.QueueEmpty:
                    break
            logger.debug(
                "[WebSocketConnection] 队列已清空并移除: request_id=%s 清理消息数=%d",
                rid,
                drained_count,
            )

    def _expire_cancelled_request_id(self, rid: str) -> None:
        self._cancelled_request_ids.pop(rid, None)
        logger.debug("[WebSocketConnection] 已取消标记已清理: request_id=%s", rid)


# ---------------------------------------------------------------------------
# Mock AgentServer（协议兼容，供示例或测试使用）
# ---------------------------------------------------------------------------


async def mock_agent_server_handler(ws: Any) -> None:
    """
    协议兼容的 Mock AgentServer：按 is_stream 回 E2AResponse 线 JSON（与生产 AgentServer 一致）。
    """
    import websockets
    from e2a.wire_codec import (
        encode_agent_chunk_for_wire,
        encode_agent_response_for_wire,
    )

    try:
        while True:
            raw = await ws.recv()
            data = json.loads(raw)
            req_id = data.get("request_id", "")
            ch_id = data.get("channel") or data.get("channel_id", "")
            params = data.get("params", {})
            is_stream = data.get("is_stream", False)
            params_str = json.dumps(params, ensure_ascii=False) if isinstance(params, dict) else str(params)

            if is_stream:
                for i, part in enumerate(["流式-1 ", "流式-2 ", "流式-3(完)"]):
                    chunk = AgentResponseChunk(
                        request_id=req_id,
                        channel_id=ch_id,
                        payload={"content": part},
                        is_complete=i == 2,
                    )
                    wire = encode_agent_chunk_for_wire(
                        chunk, response_id=req_id, sequence=i
                    )
                    await ws.send(json.dumps(wire, ensure_ascii=False))
            else:
                meta = data.get("metadata") or data.get("channel_context")
                if meta is not None and not isinstance(meta, dict):
                    meta = None
                resp = AgentResponse(
                    request_id=req_id,
                    channel_id=ch_id,
                    ok=True,
                    payload={"content": f"Echo: {params_str}"},
                    metadata=dict(meta) if isinstance(meta, dict) else None,
                )
                wire = encode_agent_response_for_wire(resp, response_id=req_id)
                await ws.send(json.dumps(wire, ensure_ascii=False))
    except websockets.exceptions.ConnectionClosed:
        pass
    except Exception as e:
        logger.exception("[MockAgentServer] 处理异常: %s", e)


async def run_mock_agent_server(
    host: str = "127.0.0.1",
    port: int = 8000,
) -> Any:
    """
    启动 Mock AgentServer（使用 mock_agent_server_handler），监听 host:port。
    返回 Server，调用方需在结束时 server.close(); await server.wait_closed()。
    websockets 14+ 使用 legacy.server.serve，与 legacy 客户端一致，避免 InvalidMessage。
    """
    try:
        from websockets.legacy.server import serve as legacy_serve
        server = await legacy_serve(mock_agent_server_handler, host, port)
    except ImportError:
        import websockets
        server = await websockets.serve(mock_agent_server_handler, host, port)
    logger.info("[MockAgentServer] 已启动: ws://%s:%s", host, port)
    return server


# ---------------------------------------------------------------------------
# 自验证：内存 Mock 服务端 + main
# ---------------------------------------------------------------------------


async def _run_verification() -> None:
    """用内存 Mock 服务端验证 WebSocketConnection 的 connect/send_request/send_request_stream."""
    from e2a.gateway_normalize import e2a_from_agent_fields

    port = 18765
    uri = f"ws://127.0.0.1:{port}"
    server = await run_mock_agent_server("127.0.0.1", port)
    logger.info("[main] Mock AgentServer 已启动: %s", uri)

    client = WebSocketConnection()
    try:
        await client.connect(uri)

        # 1. 非流式请求
        req1 = e2a_from_agent_fields(
            request_id="req-1",
            channel_id="ch-1",
            session_id="sess-1",
            params={"message": "你好"},
        )
        resp1 = await client.send_request(req1)
        assert resp1.request_id == "req-1"
        assert resp1.ok is True
        assert "Echo:" in str(resp1.payload)
        logger.info("[main] 非流式验证通过: payload=%s", resp1.payload)

        # 2. 流式请求
        req2 = e2a_from_agent_fields(
            request_id="req-2",
            channel_id="ch-1",
            session_id="sess-1",
            params={"message": "流式测试"},
        )
        chunks = []
        async for ch in client.send_request_stream(req2):
            chunks.append(ch)
        assert len(chunks) == 3
        assert chunks[-1].is_complete
        full_content = "".join(c.payload.get("content", "") for c in chunks if c.payload)
        logger.info("[main] 流式验证通过: 共 %s 个 chunk, 拼接内容=%r", len(chunks), full_content)
    finally:
        await client.disconnect()
        server.close()
        await server.wait_closed()
    logger.info("[main] 验证完成，功能正常")


def main() -> None:
    """入口：配置日志并运行自验证."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s.%(msecs)03d %(name)s %(levelname)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    asyncio.run(_run_verification())


if __name__ == "__main__":
    main()
