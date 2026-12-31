# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Request-scoped HTTP outbounds for Gateway Web HTTP (JSON unary / SSE)."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Any, AsyncIterator, Protocol, runtime_checkable

from agent_gateway.enterprise import is_enterprise

logger = logging.getLogger(__name__)

# Agent ``session.create`` rejects params.session_id (restore via session.switch).
_METHODS_WITHOUT_PARAM_SESSION_ID = frozenset({"session.create"})

# Session-agnostic read RPCs that may be called without a client session. Sharing
# one per-user route session keeps a full runtime scope from blocking reads such
# as ``session.list`` / ``team.list`` (the latter already calls bind_param=False).
_SHARED_ROUTE_READ_METHODS = frozenset(
    {
        "session.list",
        "session.archived.list",
        "project.list",
        "project.pinned_sessions",
        "project.info",
        "project.get_sessions",
        "project.get_cron_sessions",
        "config.get",
        "models.list",
        "locale.get_conf",
    }
)


def _shared_user_route_session_id(params: dict[str, Any]) -> str:
    """没有客户端会话号的 HTTP 请求按用户共用一条路由会话。

    企业版服务的并发名额很小。语言配置、项目列表和专家目录如果每次都新开
    ``webhttp_`` 路由键，会把名额占满，随后的 session.create 直接失败。
    """
    user = str(params.get("user_id") or "").strip()
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in user)
    return f"shared_user_{cleaned or 'default'}"


def bind_http_session(
    method: str,
    params: dict[str, Any] | None,
    *,
    header_session_id: str = "",
    bind_param: bool = True,
) -> tuple[str, dict[str, Any]]:
    """Return ``(envelope_session_id, params)`` for an HTTP call.

    Envelope session_id is always set (routing / request outbound). Client-supplied
    ``params.session_id`` is not invented for methods that Agent rejects.
    When ``bind_param`` is False, a missing session_id is not injected into
    params (settings / catalog RPCs).
    """
    out = dict(params or {})
    client_sid = str(out.get("session_id") or header_session_id or "").strip()
    if method in _METHODS_WITHOUT_PARAM_SESSION_ID:
        out.pop("session_id", None)
        if method == "session.create" and not str(out.get("create_token") or "").strip():
            out["create_token"] = uuid.uuid4().hex
        return f"webhttp_{uuid.uuid4().hex[:12]}", out
    # 不往 params 写会话号的调用只需要路由亲和。按用户复用，避免每次请求占一个名额。
    shared_sid = ""
    if not client_sid and (
        str(method).startswith("agent_templates.")
        or not bind_param
        or method in _SHARED_ROUTE_READ_METHODS
    ):
        shared_sid = _shared_user_route_session_id(out)
    envelope = client_sid or shared_sid or f"webhttp_{uuid.uuid4().hex[:12]}"
    if not bind_param:
        if client_sid:
            out["session_id"] = client_sid
        else:
            out.pop("session_id", None)
        return envelope, out
    if shared_sid and method in _SHARED_ROUTE_READ_METHODS:
        # 会话无关的只读调用只复用路由亲和，不把共享会话号写进 params，
        # 否则 Agent 会把列表请求当成单会话查询。
        out.pop("session_id", None)
        return envelope, out
    if not client_sid:
        out.setdefault("session_id", envelope)
    else:
        out["session_id"] = client_sid
    return envelope, out


def _is_sse_end_frame(frame: dict[str, Any], req_id: str = "") -> bool:
    ev = str(frame.get("event") or "")
    if ev == "chat.error":
        return True
    # 企业版 HTTP/SSE 的 chat.final 只结束当前回复段，必须继续转发到
    # processing_status(false)；个人版维持原有 chat.final 终止语义。
    if ev == "chat.final":
        if not is_enterprise():
            return True
        return False
    payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
    if ev == "chat.processing_status" and payload.get("is_processing") is False:
        if not is_enterprise():
            return False
        # idle 只关灯。企业版回复连接留到没有 idle 的结束帧。
        if payload.get("idle") is True:
            return False
        # cancel-replace 时旧 rid 的 false 可能落到新 SSE；只结束本连接自己的流。
        frame_rid = str(payload.get("request_id") or "").strip()
        sse_rid = str(req_id or "").strip()
        if sse_rid and frame_rid and frame_rid != sse_rid:
            return False
        return True
    return ev == "history.message" and payload.get("status") == "done"


# Internal marker: request stream finished publishing. Not forwarded to clients.
HTTP_SSE_STREAM_ENDED_KEY = "_http_sse_stream_ended"

_CONTENT_OPEN_EVENTS = frozenset({
    "chat.delta",
    "chat.tool_call",
    "chat.tool_result",
    "chat.reasoning",
})


def _frame_payload(frame: dict[str, Any]) -> dict[str, Any]:
    payload = frame.get("payload")
    return payload if isinstance(payload, dict) else {}


def _frame_request_id(frame: dict[str, Any]) -> str:
    payload = _frame_payload(frame)
    return str(payload.get("request_id") or frame.get("id") or "").strip()


# 与 WebSocket writer 同一套合并口径：连续同类文字片拼进已排队的尾帧，
# 避免 SSE 出站队列被逐 token 小片提前塞满。
_SSE_COALESCE_EVENT_TYPES = frozenset({"chat.delta", "chat.reasoning"})
_SSE_COALESCE_MAX_FRAMES = 32


def _coalescible_sse_frame(frame: Any) -> tuple[dict[str, Any], str] | None:
    if not isinstance(frame, dict) or frame.get("type") != "event":
        return None
    if frame.get("event") not in _SSE_COALESCE_EVENT_TYPES:
        return None
    payload = frame.get("payload")
    if not isinstance(payload, dict):
        return None
    content = payload.get("content")
    if not isinstance(content, str):
        return None
    return frame, content


def _same_sse_stream_identity(left: dict[str, Any], right: dict[str, Any]) -> bool:
    if left.get("event") != right.get("event") or left.get("type") != right.get("type"):
        return False
    left_payload = left["payload"]
    right_payload = right["payload"]
    for key in set(left_payload) | set(right_payload):
        if key == "content":
            continue
        if left_payload.get(key) != right_payload.get(key):
            return False
    return True


class _SseFrameQueue(asyncio.Queue):
    """asyncio.Queue with a tail peek so SSE can merge into the newest queued frame."""

    def peek_tail(self) -> dict[str, Any] | None:
        queued = self._queue
        if not queued:
            return None
        tail = queued[-1]
        return tail if isinstance(tail, dict) else None

    def replace_tail(self, frame: dict[str, Any]) -> None:
        queued = self._queue
        if queued:
            queued[-1] = frame


def _is_own_processing_false(frame: dict[str, Any], req_id: str = "") -> bool:
    if str(frame.get("event") or "") != "chat.processing_status":
        return False
    payload = _frame_payload(frame)
    if payload.get("is_processing") is not False:
        return False
    frame_rid = str(payload.get("request_id") or "").strip()
    sse_rid = str(req_id or "").strip()
    if sse_rid and frame_rid and frame_rid != sse_rid:
        return False
    return True


def _normalize_frame(data: Any) -> dict[str, Any] | None:
    if isinstance(data, dict):
        return data
    if isinstance(data, (bytes, bytearray)):
        try:
            data = data.decode("utf-8")
        except Exception:  # noqa: BLE001
            return None
    if isinstance(data, str):
        try:
            parsed = json.loads(data)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


@runtime_checkable
class Outbound(Protocol):
    """Minimal request-scoped reply target for Web HTTP."""

    is_http_outbound: bool
    closed: bool
    outbound_id: str

    def accept_frame(self, frame: dict[str, Any]) -> bool:
        ...

    async def close(self) -> None:
        ...


async def release_request_outbound(
    channel: Any, outbound: Outbound | None, *, caller_logger: logging.Logger,
) -> None:
    """Release a request outbound without masking the HTTP response or suppressing cancellation."""
    if outbound is None:
        return
    try:
        await channel.unregister_request_outbound(outbound)
    except Exception:  # noqa: BLE001
        caller_logger.debug("[WebHTTP] unregister_request_outbound failed", exc_info=True)


class _HttpOutboundBase:
    """Shared fields for JSON / SSE HTTP outbounds."""

    is_http_outbound = True
    _frames: asyncio.Queue[dict[str, Any] | None]

    def __init__(
        self,
        *,
        headers: dict[str, str] | None = None,
        remote: tuple[str, int] = ("127.0.0.1", 0),
        path: str = "/api/v1",
        session_id: str = "",
    ) -> None:
        self.request_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        self.remote_address = remote
        self.path = path
        self.session_id = str(session_id or "")
        self.closed = False
        self.outbound_id = uuid.uuid4().hex
        # Compatible with WebChannel metadata.ws_id / _lookup_peer.
        self._jiuwen_ws_id = self.outbound_id

    async def reply(
        self,
        req_id: str,
        *,
        ok: bool,
        payload: dict[str, Any] | None = None,
        error: str | None = None,
        code: str | None = None,
    ) -> None:
        frame: dict[str, Any] = {
            "type": "res",
            "id": req_id,
            "ok": ok,
            "payload": payload or {},
        }
        if not ok:
            frame["error"] = error or "request failed"
            if code:
                frame["code"] = code
        self.accept_frame(frame)

    def emit(
        self,
        event: str,
        payload: dict[str, Any],
        *,
        seq: int | None = None,
        stream_id: str | None = None,
    ) -> None:
        frame: dict[str, Any] = {"type": "event", "event": event, "payload": payload}
        if seq is not None:
            frame["seq"] = seq
        if stream_id is not None:
            frame["stream_id"] = stream_id
        self.accept_frame(frame)

    def accept_frame(self, frame: dict[str, Any]) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    async def send(self, data: str | bytes) -> None:
        """Compat with writer-style ``ws.send`` (JSON string or bytes)."""
        if self.closed:
            raise ConnectionError("http outbound closed")
        frame = _normalize_frame(data)
        if frame is not None:
            self.accept_frame(frame)

    async def close(self) -> None:
        if self.closed:
            return
        from agent_gateway.channel_manager.web.sensitive_mask import drop_connection_streams

        self.closed = True
        drop_connection_streams(self.outbound_id)
        try:
            self._frames.put_nowait(None)
        except asyncio.QueueFull:
            pass


class HttpJsonOutbound(_HttpOutboundBase):
    """Capture the matching ``res`` frame for unary HTTP handlers."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._frames: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=256)

    def accept_frame(self, frame: dict[str, Any]) -> bool:
        if self.closed:
            return False
        try:
            self._frames.put_nowait(frame)
        except asyncio.QueueFull:  # pragma: no cover
            logger.warning("[WebHTTP] HttpJsonOutbound queue full; dropping frame")
            return False
        return True

    async def wait_response(
        self,
        req_id: str,
        *,
        timeout: float = 60.0,
        result_event: str | None = None,
        await_user_answer_result: bool = False,
    ) -> dict[str, Any]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        accepted_payload: dict[str, Any] = {}
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return {
                    "type": "res",
                    "id": req_id,
                    "ok": False,
                    "error": "request timeout",
                    "code": "TIMEOUT",
                    "payload": {},
                }
            try:
                frame = await asyncio.wait_for(self._frames.get(), timeout=remaining)
            except asyncio.TimeoutError:
                return {
                    "type": "res",
                    "id": req_id,
                    "ok": False,
                    "error": "request timeout",
                    "code": "TIMEOUT",
                    "payload": {},
                }
            if frame is None:
                return {
                    "type": "res",
                    "id": req_id,
                    "ok": False,
                    "error": "connection closed",
                    "code": "INTERNAL_ERROR",
                    "payload": {},
                }
            if frame.get("type") == "res" and frame.get("id") == req_id:
                payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
                if (await_user_answer_result and frame.get("ok") is True
                        and not isinstance(payload.get("resolved"), bool)):
                    continue
                if (
                    result_event and frame.get("ok", True)
                    and payload.get("accepted") is True
                    and payload.get("event_type") != result_event
                ):
                    # Keep the request outbound alive until the operation settles.
                    accepted_payload = payload
                    continue
                return frame
            if result_event and frame.get("type") == "event" and frame.get("event") == result_event:
                payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
                if payload.get("session_id") != self.session_id:
                    logger.warning(
                        "[WebHTTP] Ignoring final event with mismatched session: "
                        "request_id=%s event=%s event_id=%s expected_session_id=%s actual_session_id=%s",
                        req_id, result_event, frame.get("id") or payload.get("request_id"),
                        self.session_id, payload.get("session_id"),
                    )
                    continue
                # WebChannel only routes interrupt events to the originating
                # JSON outbound, never via its session-broadcast fallback.
                return {
                    "type": "res", "id": req_id, "ok": True,
                    "payload": {**accepted_payload, **payload, "event_type": result_event},
                }
            # 单次请求若被收成 chat.error 事件，不能继续空等 res。
            if frame.get("type") == "event" and frame.get("event") == "chat.error":
                payload = frame.get("payload") if isinstance(frame.get("payload"), dict) else {}
                frame_rid = str(payload.get("request_id") or frame.get("id") or "")
                if frame_rid == req_id:
                    return {
                        "type": "res",
                        "id": req_id,
                        "ok": False,
                        "error": payload.get("error") or payload.get("message") or "request failed",
                        "code": payload.get("code") or "INTERNAL_ERROR",
                        "payload": payload,
                    }

# 出站队列满时写入错误帧，避免把残缺流当成成功结束。
SSE_OUTBOUND_OVERFLOW = "SSE_OUTBOUND_OVERFLOW"


class HttpSseOutbound(_HttpOutboundBase):
    """Queue outbound frames for SSE / history aggregation consumers."""

    def __init__(self, *, maxsize: int = 512, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.session_live = False
        self._maxsize = max(1, int(maxsize))
        # 多留一格，让同一事件循环回合内的突发写入先入队，等消费者下一拍取走。
        # 过载只在 put_nowait 真正 QueueFull 时判定；终止信号不占数据队列容量。
        self._frames: asyncio.Queue[dict[str, Any] | None] = _SseFrameQueue(maxsize=self._maxsize + 1)
        self._overloaded = False
        self._sse_req_id = ""
        self._content_open = False
        self._saw_final = False
        self._request_stream_ended = False
        self._held_processing_status: dict[str, Any] | None = None
        self._tail_coalesce_count = 0

    def bind_sse_request_id(self, req_id: str) -> None:
        rid = str(req_id or "").strip()
        if rid:
            self._sse_req_id = rid

    def _queued_tail(self) -> dict[str, Any] | None:
        peek = getattr(self._frames, "peek_tail", None)
        if not callable(peek):
            return None
        tail = peek()
        return tail if isinstance(tail, dict) else None

    def _try_merge_queued_tail(self, frame: dict[str, Any]) -> bool:
        if self._tail_coalesce_count >= _SSE_COALESCE_MAX_FRAMES:
            return False
        incoming = _coalescible_sse_frame(frame)
        tail = self._queued_tail()
        queued = _coalescible_sse_frame(tail) if tail is not None else None
        if incoming is None or queued is None:
            return False
        if not _same_sse_stream_identity(queued[0], incoming[0]):
            return False
        payload = dict(queued[0]["payload"])
        payload["content"] = queued[1] + incoming[1]
        # 同一原帧会分发给多个连接，队尾只能换成新对象，不能改共享 dict。
        merged = dict(queued[0])
        merged["payload"] = payload
        replace_tail = getattr(self._frames, "replace_tail", None)
        if callable(replace_tail):
            replace_tail(merged)
        else:
            return False
        self._tail_coalesce_count += 1
        return True

    def _enqueue_frame(self, frame: dict[str, Any]) -> bool:
        if self._try_merge_queued_tail(frame):
            return True
        try:
            self._frames.put_nowait(frame)
        except asyncio.QueueFull:
            self._mark_overloaded()
            return False
        self._tail_coalesce_count = 1 if _coalescible_sse_frame(frame) is not None else 0
        return True

    def _should_hold_processing_status(self, frame: dict[str, Any]) -> bool:
        if self.session_live or not is_enterprise():
            return False
        if not _is_own_processing_false(frame, self._sse_req_id):
            return False
        payload = _frame_payload(frame)
        if payload.get("idle") is True:
            return False
        if payload.get("awaiting_user_input") is True:
            return False
        if payload.get("goal_stream_terminal") is True:
            return False
        if self._request_stream_ended:
            return False
        # Hold only after this round has started emitting body/tool frames and
        # the content terminal has not been queued yet.
        return self._content_open and not self._saw_final

    def note_request_stream_ended(self) -> None:
        self._request_stream_ended = True
        self.release_held_processing_status()

    def _note_accepted_event(self, frame: dict[str, Any]) -> None:
        if frame.get("type") != "event":
            return
        event = str(frame.get("event") or "")
        if event in _CONTENT_OPEN_EVENTS:
            self._content_open = True
            self._saw_final = False
            return
        if event == "chat.final":
            self._saw_final = True

    def release_held_processing_status(self) -> bool:
        held = self._held_processing_status
        if held is None or self.closed or self._overloaded:
            self._held_processing_status = None
            return False
        self._held_processing_status = None
        logger.debug(
            "[WebHTTP] release held processing_status request_id=%s session_id=%s",
            self._sse_req_id or _frame_request_id(held),
            self.session_id,
        )
        return self._enqueue_frame(held)

    async def close(self) -> None:
        if self.closed:
            return
        self.note_request_stream_ended()
        await super().close()

    def _overflow_error_frame(self) -> dict[str, Any]:
        return {
            "type": "event",
            "event": "chat.error",
            "payload": {
                "error": "SSE outbound queue overflow",
                "code": SSE_OUTBOUND_OVERFLOW,
                "session_id": self.session_id,
            },
        }

    def _mark_overloaded(self) -> None:
        if self._overloaded:
            return
        self._overloaded = True
        logger.warning(
            "[WebHTTP] HttpSseOutbound overflow outbound_id=%s session_id=%s; ending stream",
            self.outbound_id,
            self.session_id,
        )

    def _overflow_ready(self) -> bool:
        """True when queued data has been drained and the overflow error can be emitted."""
        return self._overloaded and self._frames.empty()

    async def iter_open_frames(
        self,
        *,
        keepalive: float = 10.0,
    ) -> AsyncIterator[dict[str, Any]]:
        """把帧一直送出去。灭灯、chat.final、错误都不结束这条订阅。"""
        while True:
            if self._overflow_ready():
                yield self._overflow_error_frame()
                return
            try:
                frame = await asyncio.wait_for(self._frames.get(), timeout=keepalive)
            except asyncio.TimeoutError:
                if self.closed:
                    if self._overloaded:
                        yield self._overflow_error_frame()
                    return
                yield {"type": "keepalive"}
                continue
            if frame is None:
                if self._overloaded:
                    yield self._overflow_error_frame()
                return
            yield frame
            if self._overflow_ready():
                yield self._overflow_error_frame()
                return

    def accept_frame(self, frame: dict[str, Any]) -> bool:
        if self.closed or self._overloaded:
            return False
        if frame.get("type") == "res" and frame.get("id"):
            self.bind_sse_request_id(str(frame.get("id") or ""))
        if self._should_hold_processing_status(frame):
            self._held_processing_status = frame
            logger.debug(
                "[WebHTTP] hold processing_status until chat.final request_id=%s session_id=%s",
                self._sse_req_id or _frame_request_id(frame),
                self.session_id,
            )
            return True
        queued = self._enqueue_frame(frame)
        if not queued:
            return False
        self._note_accepted_event(frame)
        if str(frame.get("event") or "") == "chat.final":
            self.release_held_processing_status()
        elif str(frame.get("event") or "") == "chat.error":
            self._held_processing_status = None
        return True

    async def iter_sse_frames(
        self,
        req_id: str,
        *,
        timeout: float = 0.0,
        idle_timeout: float = 0.0,
        keepalive: float = 30.0,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield frames until stream end, optional total timeout, or optional idle timeout.

        ``timeout<=0`` means no total lifetime cap (long agent runs stay open).
        ``idle_timeout<=0`` emits keepalive while waiting and does not end on silence.
        When ``idle_timeout>0``, end with ``chat.error`` if no real frame arrives
        within that idle window.
        """
        self.bind_sse_request_id(req_id)
        loop = asyncio.get_running_loop()
        total_limit = float(timeout) if timeout and timeout > 0 else 0.0
        deadline = (loop.time() + total_limit) if total_limit > 0 else None
        idle_limit = float(idle_timeout) if idle_timeout and idle_timeout > 0 else 0.0
        last_frame_at = loop.time()
        ping = max(float(keepalive), 0.5)
        while True:
            if self._overflow_ready():
                yield self._overflow_error_frame()
                return
            if self.closed and self._frames.empty():
                return
            now = loop.time()
            remaining = (deadline - now) if deadline is not None else None
            if remaining is not None and remaining <= 0:
                yield {
                    "type": "event",
                    "event": "chat.error",
                    "payload": {"error": "stream timeout", "session_id": ""},
                }
                return
            if idle_limit > 0 and (now - last_frame_at) >= idle_limit:
                yield {
                    "type": "event",
                    "event": "chat.error",
                    "payload": {"error": "stream idle timeout", "session_id": ""},
                }
                return
            wait_for = ping if remaining is None else min(remaining, ping)
            if idle_limit > 0:
                wait_for = min(wait_for, idle_limit - (now - last_frame_at))
            wait_for = max(wait_for, 0.05)
            try:
                frame = await asyncio.wait_for(self._frames.get(), timeout=wait_for)
            except asyncio.TimeoutError:
                if idle_limit > 0 and (loop.time() - last_frame_at) >= idle_limit:
                    yield {
                        "type": "event",
                        "event": "chat.error",
                        "payload": {"error": "stream idle timeout", "session_id": ""},
                    }
                    return
                yield {"type": "keepalive"}
                continue
            if frame is None:
                if self._overloaded:
                    yield self._overflow_error_frame()
                return
            last_frame_at = loop.time()
            ftype = frame.get("type")
            if ftype == "res" and frame.get("id") == req_id:
                yield frame
                if not frame.get("ok", True):
                    return
                if self._overflow_ready():
                    yield self._overflow_error_frame()
                    return
                continue
            if ftype == "event":
                yield frame
                if self._overflow_ready():
                    yield self._overflow_error_frame()
                    return
                if _is_sse_end_frame(frame, req_id):
                    return
