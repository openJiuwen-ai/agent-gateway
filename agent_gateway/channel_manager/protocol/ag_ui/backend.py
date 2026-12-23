"""Reuse Gateway E2A routing and credential preparation for HTTP runs."""

from __future__ import annotations

import asyncio
import time
from contextlib import aclosing
from typing import Any

from e2a.gateway_normalize import e2a_from_agent_fields
from e2a.message import ReqMethod

from agent_gateway.routing.e2a_proxy import fetch_agent_unary
from agent_gateway.southbound.control.runtime import AgentAdmissionError, failed_before_dispatch

from .identity import AgUIIdentity
from .store import AGUIError


class DispatchRejected(AGUIError):
    """The run did not reach the host. Its original pending batch is intact."""


def cancelled_before_dispatch(exc: BaseException, request_id: str) -> bool:
    # asyncio.timeout wraps the original cancellation as its direct cause.
    cancelled = exc.__cause__ if isinstance(exc, TimeoutError) else exc
    return isinstance(cancelled, asyncio.CancelledError) and failed_before_dispatch(cancelled, request_id)


def _routing(principal: str | AgUIIdentity) -> tuple[str, dict[str, Any] | None]:
    if isinstance(principal, AgUIIdentity):
        return principal.user_id, principal.e2a_metadata()
    return principal, None


class E2ABackend:
    def __init__(self, channel: Any):
        self.channel = channel

    @property
    def client(self):
        return getattr(self.channel, "ag_ui_agent_client", None)

    async def unary(self, method: ReqMethod, principal: str | AgUIIdentity, session_id: str | None, params: dict):
        user_id, metadata = _routing(principal)
        ok, payload = await fetch_agent_unary(
            agent_client=self.client, req_method=method, params=params,
            session_id=session_id, user_id=user_id, metadata=metadata, channel_id="ag-ui", label="ag-ui",
            report_admission_status=isinstance(principal, AgUIIdentity),
        )
        if not ok:
            code = str(payload.get("code") or "HOST_ERROR")
            if isinstance(principal, AgUIIdentity):
                if code == "FORBIDDEN":
                    raise AGUIError("Agent access denied", code, 403)
                if code == "SERVICE_UNAVAILABLE":
                    raise AGUIError("Agent service unavailable", code, 503)
            raise AGUIError("AgentServer request failed", code, 502)
        return payload

    async def create(self, principal: str | AgUIIdentity, token: str) -> str:
        payload = await self.unary(ReqMethod.SESSION_CREATE, principal, None, {"create_token": token})
        sid = payload.get("session_id")
        if not isinstance(sid, str) or not sid:
            raise AGUIError("session.create returned no session ID", "HOST_PROTOCOL_ERROR", 502)
        return sid

    async def delete(self, principal: str | AgUIIdentity, session_id: str) -> None:
        await self.unary(
            ReqMethod.SESSION_DELETE, principal, session_id, {"session_id": session_id},
        )

    async def history(self, principal: str | AgUIIdentity, session_id: str) -> list[dict]:
        records = []
        page = 1
        while True:
            payload = await self.unary(ReqMethod.HISTORY_GET, principal, session_id,
                                       {"session_id": session_id, "page_idx": page})
            messages = payload.get("messages")
            total = payload.get("total_pages")
            if not isinstance(messages, list) or not isinstance(total, int) or total < page:
                raise AGUIError("invalid history response", "HOST_PROTOCOL_ERROR", 502)
            records.extend(messages)
            if page == total:
                return records
            page += 1

    async def stream(self, principal: str | AgUIIdentity, session_id: str, request_id: str, params: dict):
        handler = getattr(self.channel, "ag_ui_message_handler", None)
        if isinstance(handler, dict):
            handler = handler.get("value")
        if handler is None or self.client is None:
            raise DispatchRejected("Gateway execution service is unavailable", "SERVICE_UNAVAILABLE", 503)
        user_id, metadata = _routing(principal)
        envelope = e2a_from_agent_fields(
            request_id=request_id, channel_id="ag-ui", session_id=session_id,
            req_method=ReqMethod.CHAT_SEND, params=params, is_stream=True,
            timestamp=time.time(), user_id=user_id, metadata=metadata,
        )
        try:
            async with aclosing(handler.stream_application_request(envelope)) as stream:
                async for chunk in stream:
                    # A chunk's own request_id can identify an interaction.
                    yield chunk.payload or {}
        except AgentAdmissionError as exc:
            if exc.code == "FORBIDDEN":
                raise DispatchRejected("Agent access denied", exc.code, 403) from None
            raise DispatchRejected("Agent admission unavailable", "SERVICE_UNAVAILABLE", 503) from None
        except Exception as exc:
            if not failed_before_dispatch(exc, request_id):
                raise
            raise DispatchRejected("Agent route unavailable", "SERVICE_UNAVAILABLE", 503) from None

    async def cancel(self, principal: str | AgUIIdentity, session_id: str, request_id: str) -> bool:
        payload = await self.unary(ReqMethod.CHAT_CANCEL, principal, session_id, {
            "intent": "cancel", "target_request_id": request_id, "wait_for_stop": True,
        })
        return payload.get("success") is True and payload.get("target_request_id") == request_id
