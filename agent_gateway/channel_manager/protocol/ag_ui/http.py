"""AG-UI endpoint on the existing WebChannel HTTP service."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

import anyio
from ag_ui.core import (
    BaseEvent, RunAgentInput, RunErrorEvent, RunFinishedEvent, RunStartedEvent,
    TextMessageContentEvent, TextMessageEndEvent, TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import ValidationError

from agent_gateway.common.security.ws_origin import (
    is_allowed_browser_origin,
    is_origin_check_enabled,
)
from agent_gateway.enterprise.user_plane_auth.enabled import AG_UI_RUN_PATH, user_plane_enabled
from agent_gateway.extensions_v2.business_models import (
    BusinessContext, ProjectInput, ProjectedFrames, ProtocolFrame, RecipientSpec,
)
from .adapter import assemble_input, input_message, normalize_input, validate_run
from .backend import DispatchRejected, E2ABackend, cancelled_before_dispatch
from .events import EXECUTION_STATUS, EventMapper, execution_state
from .identity import AgUIIdentity, resolve_enterprise_identity
from .store import AGUIError, Claim, SqliteThreadStore, ThreadKey, ThreadStore, ThreadStoreProtocol

logger = logging.getLogger(__name__)
RUN_PATH = AG_UI_RUN_PATH
MAX_BODY_BYTES = 2 * 1024 * 1024
ANONYMOUS_PRINCIPAL = "anonymous"
_T = TypeVar("_T")


@dataclass(frozen=True)
class AGUIConfig:
    store_path: Path | None = None
    execution_timeout: float = 600
    cancel_timeout: float = 20
    store_timeout: float = 30


async def _store_io(operation: Awaitable[_T], timeout: float) -> _T:
    """Do not expose SQL, credentials or snapshot contents in protocol errors."""
    try:
        # Unlike asyncio.timeout, this respects run_sync's non-abandoning
        # cancellation scope once a SQLite worker has started its transaction.
        with anyio.fail_after(timeout, shield=True):
            return await operation
    except AGUIError:
        raise
    except Exception as exc:
        logger.warning("AG-UI storage operation failed error=%s", type(exc).__name__)
        raise AGUIError("Thread storage unavailable", "STORE_UNAVAILABLE", 503) from exc


async def _store_write(operation: Awaitable[None], timeout: float) -> None:
    """Settle the write even on a direct Task.cancel() from the ASGI server."""
    with anyio.CancelScope(shield=True):
        task = asyncio.create_task(_store_io(operation, timeout))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # A disconnect and server shutdown can both cancel the response.
            # asyncio.wait never propagates another cancellation to the writer.
            while not task.done():
                try:
                    await asyncio.wait((task,))
                except asyncio.CancelledError:
                    continue
            if not task.cancelled():
                task.exception()  # Observe any storage error, preserving cancellation.
            raise


def _cors_headers(request: Request) -> dict[str, str]:
    if not is_origin_check_enabled():
        return {"Access-Control-Allow-Origin": "*"}

    origin = request.headers.get("origin")
    if not is_allowed_browser_origin(origin):
        raise AGUIError("Origin is not allowed", "ORIGIN_NOT_ALLOWED", 403)
    headers = {"Vary": "Origin"}
    if origin is not None:
        headers["Access-Control-Allow-Origin"] = origin
    return headers


async def _handshake_user(channel: Any, request: Request) -> str | None:
    result = await channel.authenticate_handshake(
        path=RUN_PATH, headers=request.headers,
        remote=request.client.host if request.client else "", channel="web",
    )
    if result is None:
        return None
    identity = str(getattr(result, "user_id", "") or "").strip()
    if not bool(getattr(result, "success", False)) or not identity:
        raise AGUIError("Unauthorized", "UNAUTHORIZED", 401)
    return identity


async def _prepare_run(channel: Any, request: Request) -> tuple[str | AgUIIdentity, RunAgentInput]:
    # An existing handshake hook may still deny a request. A successful hook
    # alone cannot grant enterprise access or select an Agent.
    bound_user = await _handshake_user(channel, request)
    enterprise = user_plane_enabled()
    if enterprise and request.headers.get("cookie") and not request.headers.get("authorization"):
        # A cookie must not turn a cross-site simple form POST into an execution.
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise AGUIError("Expected application/json", "INVALID_CONTENT_TYPE", 415)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            raise AGUIError("request body is too large", "BODY_TOO_LARGE", 413)
    try:
        if not enterprise:
            return bound_user or ANONYMOUS_PRINCIPAL, RunAgentInput.model_validate_json(body)
        # The file-route guard inspects only small bodies with a Content-Length.
        # Retain every top-level declaration, including on a chunked POST.
        raw = json.loads(body)
        if not isinstance(raw, dict):
            raise ValueError("expected object")
    except (ValueError, RecursionError) as exc:
        raise AGUIError("invalid RunAgentInput", "INVALID_INPUT", 422) from exc
    identity = await resolve_enterprise_identity(request, raw)
    if bound_user is not None and bound_user != identity.user_id:
        raise AGUIError("user mismatch", "USER_MISMATCH", 403)
    for field in ("user_id", "group_id", "bot_id", "gateway_id"):
        raw.pop(field, None)
    try:
        return identity, RunAgentInput.model_validate(raw)
    except ValidationError as exc:
        # Validation details can contain complete private prompts and state.
        raise AGUIError("invalid RunAgentInput", "INVALID_INPUT", 422) from exc


def _business_context(principal: str | AgUIIdentity, phase: str) -> BusinessContext:
    if isinstance(principal, AgUIIdentity):
        return BusinessContext(
            "ag-ui", phase, principal_id=principal.user_id,
            tenant_id=principal.group_id, provenance="authenticated", attributes={"bot_id": principal.bot_id},
        )
    return BusinessContext(
        "ag-ui", phase, principal_id=principal,
        provenance="authenticated" if principal != ANONYMOUS_PRINCIPAL else "anonymous",
    )


def _verify_history(thread: dict, records: list[dict]) -> None:
    for message in thread["messages"]:
        if message.get("local"):
            # 扩展短路产生的输入/回复没有下发宿主，不能要求宿主历史中出现。
            continue
        matched = any(
            (message["role"] in ("user", "assistant")
                and record.get("request_id") == message["request_id"]
                and record.get("role") == message["role"]
                and (message["role"] == "user" or record.get("event_type") in (
                    "chat.final", "chat.tool_call", "chat.client_tool_request")))
            or (message["role"] == "tool" and message.get("tool_call_id") is not None
                and record.get("role") == "tool"
                and record.get("tool_call_id") == message["tool_call_id"])
            for record in records if isinstance(record, dict)
        )
        if not matched:
            raise AGUIError("host history no longer matches this thread", "HISTORY_MISMATCH", 409)


def attach_ag_ui_routes(
    app: FastAPI, channel: Any, *, config: AGUIConfig | None = None,
    backend: Any = None, store: ThreadStore | ThreadStoreProtocol | None = None,
) -> None:
    config = config or AGUIConfig()
    backend = backend or E2ABackend(channel)

    db = SqliteThreadStore(store) if isinstance(store, ThreadStore) else store
    init_lock = asyncio.Lock()

    async def get_store() -> ThreadStoreProtocol:
        nonlocal db
        # Standalone FastAPI embedders can omit the WebChannel startup injection.
        if db is None:
            async with init_lock:
                if db is None:
                    from agent_gateway.storage_assembly.ag_ui import build_ag_ui_store

                    db = await build_ag_ui_store(config.store_path)
        return db

    @app.options(RUN_PATH)
    async def preflight(request: Request) -> Response:
        try:
            headers = _cors_headers(request)
        except AGUIError as exc:
            return JSONResponse({"error": str(exc), "code": exc.code}, status_code=exc.status)

        requested = {
            value.strip().lower()
            for value in request.headers.get("access-control-request-headers", "").split(",")
            if value.strip()
        }
        allowed = ["Content-Type", "Authorization", "Accept"]
        if user_plane_enabled():
            allowed.extend(("X-Group-Id", "X-Bot-Id", "X-User-Id"))
        if request.headers.get("access-control-request-method") != "POST" or not requested <= {
            name.lower() for name in allowed
        }:
            return JSONResponse(
                {"error": "preflight method or headers are not allowed", "code": "CORS_NOT_ALLOWED"},
                status_code=403,
            )
        headers.update({
            "Access-Control-Allow-Methods": "POST",
            "Access-Control-Allow-Headers": ", ".join(allowed),
        })
        return Response(status_code=204, headers=headers)

    @app.post(RUN_PATH)
    async def run_agent(request: Request) -> Response:
        headers = {
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        }
        claim: Claim | None = None

        async def save(*, release: bool = False) -> None:
            await _store_write(storage.save(claim, claim.snapshot, release=release), config.store_timeout)

        async def finish() -> None:
            try:
                await save(release=True)
            except AGUIError:
                # A connection can fail after COMMIT. Only a fully matching, released
                # snapshot containing our unique request is evidence of success.
                snapshot, active = await _store_io(storage.load(claim.key), config.store_timeout)
                if (active is not None or snapshot != claim.snapshot
                        or not any(m.get("request_id") == claim.request_id for m in snapshot["messages"])):
                    raise

        async def cleanup(*, release: bool = True) -> None:
            try:
                await save(release=release)
            except AGUIError:
                logger.warning("AG-UI claim cleanup unconfirmed request_id=%s", claim.request_id)

        try:
            headers.update(_cors_headers(request))
            principal, run = await _prepare_run(channel, request)
            validate_run(run)
            storage = await _store_io(get_store(), config.store_timeout)
            scope = principal.storage_principal() if isinstance(principal, AgUIIdentity) else principal
            key = ThreadKey(scope, run.thread_id)

            async def reserve() -> None:
                nonlocal claim
                claim = await storage.claim(key, run.run_id)

            await _store_write(reserve(), config.store_timeout)
            thread = claim.snapshot
            if (isinstance(principal, AgUIIdentity) and not thread["pending"] and run.messages
                    and run.messages[-1].role == "tool"):
                raise AGUIError("no matching pending tools", "TOOL_RESULTS_MISMATCH", 409)
            from agent_gateway.extensions_v2.business_models import (
                DirectResponse, Dropped, NormalizeInput, Rejected,
            )
            from agent_gateway.extensions_v2.business_runtime import invoke_business

            context = _business_context(principal, "message_normalize")

            async def native(value):
                return normalize_input(value.message, thread)

            normalized = await invoke_business(
                "gateway.message_normalize", NormalizeInput(context, input_message(run)), native,
            )
            terminal_input = isinstance(normalized, (DirectResponse, Dropped, Rejected))
            if terminal_input:
                # 短路不执行宿主工具；宿主侧仍挂起的工具中断无法通过本次响应收尾，
                # 消费这批结果会让线程与宿主状态永久分叉，因此有待办批时直接拒绝。
                if thread["pending"]:
                    raise AGUIError(
                        "short-circuited runs cannot consume pending tool results",
                        "TOOL_RESULTS_MISMATCH", 409,
                    )
                # 短路同样要执行原生入参校验，避免畸形或过期输入被当作已消费写入 thread。
                normalize_input(input_message(run), thread)
            else:
                # 扩展直接返回 NormalizedMessages 时不会经过 native，必须在这里对原始
                # 请求再校验一次，避免过期、缺条或错序的历史被直接交给宿主。
                normalize_input(input_message(run), thread)
            params = None
            added = []
            if not terminal_input:
                params, added = assemble_input(run, {**thread, "request_id": claim.request_id}, normalized)
                if thread["session_id"] is None:
                    thread["session_id"] = await backend.create(principal, thread["create_token"])
                    await save()
                elif thread["messages"]:
                    _verify_history(thread, await backend.history(principal, thread["session_id"]))
        except BaseException as exc:
            if claim is not None:
                await cleanup()
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(exc, AGUIError):
                return JSONResponse({"error": str(exc), "code": exc.code}, status_code=exc.status, headers=headers)
            logger.exception("AG-UI request preparation failed")
            return JSONResponse({"error": "Gateway request preparation failed", "code": "INTERNAL_ERROR"}, status_code=500, headers=headers)

        encoder = EventEncoder(accept=request.headers.get("accept"))
        entered = False
        recipient = RecipientSpec("ag-ui", run.run_id, run.thread_id)
        projection_context = _business_context(principal, "event_project")

        async def project(mapper, payload):
            async def native(value):
                candidate = deepcopy(mapper)
                return ProjectedFrames(tuple(
                    ProtocolFrame(event.type, event) for event in candidate.consume(deepcopy(value.payload))
                ))

            result = await invoke_business(
                "gateway.event_project",
                ProjectInput(projection_context, str(payload.get("event_type", "")), deepcopy(payload), recipient),
                native,
            )
            if isinstance(result, Rejected):
                raise AGUIError(result.message or result.code, result.code)
            if isinstance(result, Dropped):
                if (payload.get("event_type") == EXECUTION_STATUS
                        and payload.get("state") in {"completed", "waiting_client_tools"}):
                    raise AGUIError("terminal execution frame cannot be dropped", "INVALID_PROJECTION", 502)
                return mapper, []
            if not isinstance(result, ProjectedFrames):
                raise AGUIError("invalid AG-UI projection result", "INVALID_PROJECTION", 502)
            frames = []
            for frame in result.frames:
                if not isinstance(frame.payload, BaseEvent) or frame.event != frame.payload.type:
                    raise AGUIError("invalid AG-UI projection", "INVALID_PROJECTION", 502)
                event = frame.payload
                encoder.encode(event)
                frames.append(event)
            if not frames:
                if (payload.get("event_type") == EXECUTION_STATUS
                        and payload.get("state") in {"completed", "waiting_client_tools"}):
                    raise AGUIError(
                        "terminal execution projection produced no frames", "INVALID_PROJECTION", 502,
                    )
                return mapper, []
            candidate = deepcopy(mapper)
            candidate.accept_frames(frames, payload)
            return candidate, frames

        async def events():
            nonlocal entered
            entered = True
            mapper = EventMapper(
                run.thread_id, run.run_id, claim.request_id,
                params["client_tools"] if params else [],
            )
            accepted = False
            finalizing = False
            dispatched = False
            rejected = False
            try:
                yield encoder.encode(RunStartedEvent(thread_id=run.thread_id, run_id=run.run_id, protocol_version="1.0"))
                if terminal_input:
                    if isinstance(normalized, Rejected):
                        raise AGUIError(normalized.message or normalized.code, normalized.code)
                    direct_value = ""
                    if isinstance(normalized, DirectResponse):
                        direct_value = normalized.value
                        if not isinstance(direct_value, str):
                            raise AGUIError("direct response must be text", "NOT_SUPPORTED")
                        if direct_value:
                            for event in (
                                TextMessageStartEvent(message_id=claim.request_id, role="assistant"),
                                TextMessageContentEvent(message_id=claim.request_id, delta=direct_value),
                                TextMessageEndEvent(message_id=claim.request_id),
                            ):
                                yield encoder.encode(event)
                    # DirectResponse 和 Dropped 都已消费本次输入：登记客户端已发送的
                    # 消息、清空待提交的工具批，避免下一次 run 因历史不同步或
                    # pending 残留而永久失败。
                    for message in run.messages[len(thread["messages"]):]:
                        ref = {
                            "id": message.id, "role": message.role,
                            "request_id": claim.request_id, "local": True,
                        }
                        if message.role == "tool":
                            ref["tool_call_id"] = message.tool_call_id
                        thread["messages"].append(ref)
                    # 空文本不会下发 TextMessage 事件，客户端历史里没有这条 assistant
                    # 消息；登记它会让下一次 run 触发 HISTORY_MISMATCH。
                    if direct_value:
                        thread["messages"].append({
                            "id": claim.request_id, "role": "assistant",
                            "request_id": claim.request_id, "local": True,
                        })
                    thread["pending"] = []
                    finalizing = True
                    await finish()
                    yield encoder.encode(RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id))
                    return
                dispatched = True
                async with asyncio.timeout(config.execution_timeout):
                    async with aclosing(backend.stream(principal, thread["session_id"], claim.request_id, params)) as stream:
                        terminal = None
                        async for payload in stream:
                            if payload.get("event_type") == EXECUTION_STATUS:
                                state = execution_state(payload, claim.request_id)
                                if state == "rejected" and not accepted:
                                    rejected = True
                                    raise AGUIError("AgentServer rejected the input", "INPUT_REJECTED", 502)
                                if state == "accepted":
                                    if accepted:
                                        raise AGUIError("duplicate input receipt", "HOST_PROTOCOL_ERROR", 502)
                                    accepted = True
                                    thread["messages"].extend(added)
                                    thread["pending"] = []
                                    await save()
                                    continue
                            if payload.get("event_type") == "keepalive":
                                continue
                            if not payload or set(payload) <= {"is_complete"}:
                                continue
                            if not accepted:
                                raise AGUIError("host did not confirm input acceptance", "HOST_PROTOCOL_ERROR", 502)
                            mapper, projected = await project(mapper, payload)
                            for event in projected:
                                if isinstance(event, RunFinishedEvent):
                                    terminal = event
                                else:
                                    yield encoder.encode(event)
                        if terminal is None:
                            raise AGUIError("host stream ended without an execution outcome", "INCOMPLETE_EXECUTION", 502)
                        ref = mapper.message_ref()
                        if ref:
                            thread["messages"].append(ref)
                        thread["pending"] = mapper.calls
                # Publish only after the host stream closed and the next worker can
                # see the pending batch and acquire the thread in the same read.
                finalizing = True
                await finish()
                yield encoder.encode(terminal)
            except asyncio.CancelledError as exc:
                if not accepted and cancelled_before_dispatch(exc, claim.request_id):
                    rejected = True
                raise
            except Exception as exc:
                if not accepted and (isinstance(exc, DispatchRejected) or cancelled_before_dispatch(exc, claim.request_id)):
                    rejected = True
                if rejected:
                    # The client can retry on another replica as soon as it sees RUN_ERROR.
                    finalizing = True
                    try:
                        await save(release=True)
                    except AGUIError as storage_error:
                        exc = storage_error
                if isinstance(exc, TimeoutError):
                    exc = AGUIError("execution timed out", "EXECUTION_TIMEOUT", 504)
                logger.warning("AG-UI execution failed request_id=%s code=%s", claim.request_id, getattr(exc, "code", "INTERNAL_ERROR"))
                yield encoder.encode(RunErrorEvent(
                    message=str(exc) if isinstance(exc, AGUIError) else "Gateway execution failed",
                    code=exc.code if isinstance(exc, AGUIError) else "INTERNAL_ERROR",
                ))
            finally:
                # A lost final COMMIT acknowledgement is ambiguous. Never cancel a
                # completed host or attempt a second write over its successor.
                if not finalizing:
                    with anyio.CancelScope(shield=True):
                        release = not dispatched or rejected
                        if not release:
                            thread["blocked"] = True
                            try:
                                release = await asyncio.wait_for(
                                    backend.cancel(principal, thread["session_id"], claim.request_id),
                                    timeout=config.cancel_timeout,
                                )
                            except Exception:
                                logger.warning("AG-UI cancellation unconfirmed request_id=%s", claim.request_id)
                        await cleanup(release=release)

        class RunResponse(StreamingResponse):
            async def __call__(self, scope, receive, send):
                try:
                    await super().__call__(scope, receive, send)
                finally:
                    # ASGI >= 2.4 reports disconnect via send() raising OSError.
                    # Explicitly close the iterator so cleanup does not depend
                    # on async-generator garbage collection in that path.
                    with anyio.CancelScope(shield=True):
                        await self.body_iterator.aclose()
                        if not entered:
                            await cleanup()

        return RunResponse(events(), media_type=encoder.get_content_type(), headers=headers)
