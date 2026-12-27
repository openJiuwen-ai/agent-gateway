# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Recover missing Web chat status from AgentServer, independently of the reply stream."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from contextvars import Context
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from e2a.gateway_normalize import e2a_from_agent_fields
from e2a.message import EventType, Message, ReqMethod

from agent_gateway.common.request_identity import apply_routing_metadata, web_routing_identity
from agent_gateway.telemetry import unsampled_background_trace

if TYPE_CHECKING:
    from e2a.models import E2AEnvelope

    from agent_gateway.message_handler.message_handler import MessageHandler
    from agent_gateway.routing.agent_client import AgentServerClient

logger = logging.getLogger(__name__)

_MAX_RECOVERIES = 32
_RETRY_DELAYS = (0.15, 0.75, 2.5)
_QUERY_TIMEOUT = 1.5


@dataclass(slots=True)
class WebChatStatus:
    session_id: str
    app_id: str
    revision: int = -1
    busy: bool = False


class WebStatusRecovery:
    """Track active Web requests and a bounded number of short-lived recovery queries."""

    def __init__(self) -> None:
        self.active: dict[str, WebChatStatus] = {}
        self.pending: set[asyncio.Task[None]] = set()
        self._next_capacity_warning = 0.0

    def observe(
        self, rid: str, session_id: str | None, payload: dict[str, Any], metadata: dict[str, Any] | None,
    ) -> None:
        """Keep only the newest committed observation across stream and push delivery."""
        state = self.active.get(rid)
        if state is None or session_id != state.session_id:
            return
        if (payload.get("request_id") or rid) != rid or (payload.get("session_id") or session_id) != session_id:
            return
        if payload.get("source") == "org_expert_direct":
            return
        revision = payload.get("runtime_state_revision")
        if revision is None and isinstance(metadata, dict):
            revision = metadata.get("runtime_state_revision")
        busy = payload.get("is_processing")
        if type(revision) is int and revision > state.revision and isinstance(busy, bool):
            state.revision, state.busy = revision, busy

    def finish(
        self, handler: MessageHandler, env: E2AEnvelope, metadata: dict[str, Any] | None,
    ) -> None:
        rid = env.request_id or ""
        state = self.active.get(rid)
        if state is None:
            return
        if not state.busy or len(self.pending) >= _MAX_RECOVERIES:
            self.active.pop(rid)
            if state.busy and time.monotonic() >= self._next_capacity_warning:
                self._next_capacity_warning = time.monotonic() + 60
                logger.warning("Web status recovery at capacity, skipping excess requests")
            return

        # Retain routing only. Do not capture the original request, attachments or trace context.
        source = metadata or {}
        identity = {**web_routing_identity(source), **web_routing_identity(env.channel_context)}
        if env.user_id:
            identity["user_id"] = env.user_id
        route = apply_routing_metadata(
            {k: source[k] for k in ("app_id", "ws_id", "transport") if k in source},
            identity,
        )
        if state.app_id:
            route["app_id"] = state.app_id

        def release(done: asyncio.Task[None]) -> None:
            self.pending.discard(done)
            if self.active.get(rid) is state:
                self.active.pop(rid)

        task = asyncio.create_task(
            self._recover(handler, rid, state, route), context=Context(),
        )
        self.pending.add(task)
        task.add_done_callback(release, context=Context())

    @staticmethod
    async def read_status(
        agent_client: AgentServerClient, session_id: str, route: dict[str, Any], *, require_finished: bool = False,
    ) -> tuple[int, bool] | None:
        """Read a committed snapshot for the requested Web session only."""
        query = e2a_from_agent_fields(
            request_id=f"status_{secrets.token_hex(12)}", channel_id="web",
            session_id=session_id, user_id=route.get("user_id"), req_method=ReqMethod.SESSION_GET_METADATA,
            params={"session_id": session_id}, timestamp=time.time(), metadata=route,
        )
        response = await agent_client.send_request(query)
        payload = response.payload if response.ok else None
        if not isinstance(payload, dict) or payload.get("session_id", session_id) != session_id:
            return None
        runtime = payload.get("runtime")
        if not isinstance(runtime, dict) or runtime.get("recovery_pending"):
            return None
        if runtime.get("session_id", session_id) != session_id:
            return None
        revision, busy = runtime.get("revision"), runtime.get("is_processing")
        if type(revision) is not int or not isinstance(busy, bool):
            return None
        if require_finished and not busy and (
            runtime.get("has_unfinished") is True
            or runtime.get("execution_state") in ("waiting_for_control", "waiting_for_input", "paused")
        ):
            return None
        return revision, busy

    async def _recover(
        self, handler: MessageHandler, rid: str, state: WebChatStatus, route: dict[str, Any],
    ) -> None:
        for delay in _RETRY_DELAYS:
            # Let a late push settle the request, or the upstream reconnect.
            await asyncio.sleep(delay)
            if not state.busy or self.active.get(rid) is not state:
                return
            try:
                async with asyncio.timeout(_QUERY_TIMEOUT):
                    with unsampled_background_trace("gw.web.status.recovery", channel="web"):
                        snapshot = await self.read_status(handler.agent_client, state.session_id, route)
                    if not state.busy or self.active.get(rid) is not state:
                        return
                    if snapshot is None:
                        continue
                    revision, busy = snapshot
                    if revision <= state.revision:
                        continue
                    if busy:
                        state.revision = revision
                        continue
                    await self._relay_idle(handler, rid, state.session_id, snapshot, route)
                    return
            except Exception:
                logger.debug("Web status recovery failed request_id=%s", rid, exc_info=True)

    @staticmethod
    async def _relay_idle(
        handler: MessageHandler, rid: str, session_id: str, snapshot: tuple[int, bool], route: dict[str, Any],
    ) -> None:
        # The original HTTP reply may already have closed on chat.error. The independent
        # live subscription must receive the same revision without closing a sibling SSE.
        revision, busy = snapshot
        targets = [route]
        if route.get("transport") == "web-http" and route.get("ws_id"):
            targets.append({**route, "delivery_scope": "session_live"})
        for target in targets:
            await handler.publish_robot_messages(Message(
                id=rid, type="event", channel_id="web", app_id=route.get("app_id", ""),
                session_id=session_id, params={}, timestamp=time.time(), ok=True,
                event_type=EventType.CHAT_PROCESSING_STATUS, metadata=target,
                payload={
                    "event_type": "chat.processing_status", "request_id": rid, "session_id": session_id,
                    "runtime_state_revision": revision, "is_processing": busy, "is_complete": not busy,
                },
            ))

    async def stop(self) -> None:
        self.active.clear()
        tasks = tuple(self.pending)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
