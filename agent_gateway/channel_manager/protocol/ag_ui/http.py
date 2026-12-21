"""AG-UI endpoint on the existing WebChannel HTTP service."""

from __future__ import annotations

import asyncio
import logging
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
from ag_ui.core import (
    BaseEvent, RunAgentInput, RunErrorEvent, RunFinishedEvent, RunStartedEvent,
    TextMessageContentEvent, TextMessageEndEvent, TextMessageStartEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import ValidationError

from agent_gateway.common.paths import get_user_workspace_dir
from agent_gateway.common.security.ws_origin import (
    is_allowed_browser_origin,
    is_origin_check_enabled,
)
from agent_gateway.extensions_v2.business_models import (
    DeliveryInput, DeliveryPlan, Dropped, ProjectInput, ProjectedFrames, ProtocolFrame, RecipientSpec,
    Rejected,
)
from .adapter import assemble_input, input_message, normalize_input, validate_run
from .backend import E2ABackend
from .events import EXECUTION_STATUS, EventMapper, execution_state
from .store import AGUIError, ThreadStore

logger = logging.getLogger(__name__)
RUN_PATH = "/api/ag-ui/run"
MAX_BODY_BYTES = 2 * 1024 * 1024
ANONYMOUS_PRINCIPAL = "anonymous"


@dataclass(frozen=True)
class AGUIConfig:
    store_path: Path | None = None
    execution_timeout: float = 600
    cancel_timeout: float = 20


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


async def _principal(channel: Any, request: Request) -> str:
    result = await channel.authenticate_handshake(
        path=RUN_PATH, headers=request.headers,
        remote=request.client.host if request.client else "", channel="web",
    )
    if result is None:
        return ANONYMOUS_PRINCIPAL
    identity = str(getattr(result, "user_id", "") or "").strip()
    if not bool(getattr(result, "success", False)) or not identity:
        raise AGUIError("Unauthorized", "UNAUTHORIZED", 401)
    return identity


async def _read_run(request: Request) -> RunAgentInput:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            raise AGUIError("request body is too large", "BODY_TOO_LARGE", 413)
    try:
        return RunAgentInput.model_validate_json(body)
    except ValidationError as exc:
        # Validation details can contain complete private prompts and state.
        raise AGUIError("invalid RunAgentInput", "INVALID_INPUT", 422) from exc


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
    backend: Any = None, store: ThreadStore | None = None,
) -> None:
    config = config or AGUIConfig()
    backend = backend or E2ABackend(channel)

    def get_store() -> ThreadStore:
        nonlocal store
        if store is None:
            store = ThreadStore(config.store_path or get_user_workspace_dir() / "agent" / ".checkpoint" / "ag_ui.sqlite3")
        return store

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
        if request.headers.get("access-control-request-method") != "POST" or not requested <= {
            "content-type", "authorization", "accept",
        }:
            return JSONResponse(
                {"error": "preflight method or headers are not allowed", "code": "CORS_NOT_ALLOWED"},
                status_code=403,
            )
        headers.update({
            "Access-Control-Allow-Methods": "POST",
            "Access-Control-Allow-Headers": "Content-Type, Authorization, Accept",
        })
        return Response(status_code=204, headers=headers)

    @app.post(RUN_PATH)
    async def run_agent(request: Request) -> Response:
        headers = {
            "Cache-Control": "no-store",
            "X-Accel-Buffering": "no",
        }
        thread = None
        run = None
        principal = ""
        try:
            headers.update(_cors_headers(request))
            principal = await _principal(channel, request)
            run = await _read_run(request)
            validate_run(run)
            db = get_store()
            thread = db.claim(principal, run.thread_id, run.run_id)
            from agent_gateway.extensions_v2.business_models import (
                BusinessContext, DirectResponse, Dropped, NormalizeInput, Rejected,
            )
            from agent_gateway.extensions_v2.business_runtime import invoke_business

            context = BusinessContext(
                "ag-ui", "message_normalize", principal_id=principal,
                provenance="authenticated" if principal != ANONYMOUS_PRINCIPAL else "anonymous",
            )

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
                params, added = assemble_input(run, thread, normalized)
                if thread["session_id"] is None:
                    thread["session_id"] = await backend.create(principal, thread["create_token"])
                    db.save(principal, run.thread_id, thread)
                elif thread["messages"]:
                    _verify_history(thread, await backend.history(principal, thread["session_id"]))
        except BaseException as exc:
            if thread is not None and run is not None:
                get_store().save(principal, run.thread_id, thread, release=True)
            if isinstance(exc, (asyncio.CancelledError, KeyboardInterrupt, SystemExit)):
                raise
            if isinstance(exc, AGUIError):
                return JSONResponse({"error": str(exc), "code": exc.code}, status_code=exc.status, headers=headers)
            logger.exception("AG-UI request preparation failed")
            return JSONResponse({"error": "Gateway request preparation failed", "code": "INTERNAL_ERROR"}, status_code=500, headers=headers)

        encoder = EventEncoder(accept=request.headers.get("accept"))
        entered = False
        recipient = RecipientSpec("ag-ui", run.run_id, run.thread_id)
        projection_context = BusinessContext(
            "ag-ui", "event_project", principal_id=principal,
            provenance="authenticated" if principal != ANONYMOUS_PRINCIPAL else "anonymous",
        )
        delivery_context = BusinessContext(
            "ag-ui", "delivery_decide", principal_id=principal,
            provenance="authenticated" if principal != ANONYMOUS_PRINCIPAL else "anonymous",
        )

        async def delivery(event, payload):
            async def native(value):
                return DeliveryPlan(value.targets)

            decision = await invoke_business(
                "gateway.delivery_decide",
                DeliveryInput(delivery_context, event, payload, (recipient,)), native,
            )
            if isinstance(decision, Rejected):
                raise AGUIError(decision.message or decision.code, decision.code)
            if isinstance(decision, Dropped):
                return False
            if not isinstance(decision, DeliveryPlan):
                raise AGUIError("invalid AG-UI delivery decision", "INVALID_PROJECTION", 502)
            if not decision.targets:
                return False
            if decision.targets != (recipient,):
                raise AGUIError("AG-UI response cannot deliver to another recipient", "NOT_SUPPORTED", 502)
            return True

        def is_terminal_payload(payload):
            event_type = payload.get("event_type")
            if event_type == "chat.final":
                return True
            return (
                event_type == EXECUTION_STATUS
                and payload.get("state") in {"completed", "waiting_client_tools"}
            )

        async def project(mapper, payload):
            if not await delivery(str(payload.get("event_type", "")), payload):
                if is_terminal_payload(payload):
                    raise AGUIError("terminal execution frame cannot be dropped", "INVALID_PROJECTION", 502)
                return mapper, []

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
                if is_terminal_payload(payload):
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
                if is_terminal_payload(payload):
                    raise AGUIError(
                        "terminal execution projection produced no frames", "INVALID_PROJECTION", 502,
                    )
                return mapper, []
            candidate = deepcopy(mapper)
            candidate.accept_frames(frames, payload)
            return candidate, frames

        async def encode_output(event):
            # Lifecycle frames are protocol-mandatory and cannot be suppressed by delivery policy.
            if isinstance(event, (RunStartedEvent, RunFinishedEvent, RunErrorEvent)):
                return encoder.encode(event)
            event_type = getattr(event.type, "value", event.type)
            if await delivery(str(event_type), event.model_dump(mode="json")):
                return encoder.encode(event)
            return None

        async def events():
            nonlocal entered
            entered = True
            mapper = EventMapper(
                run.thread_id, run.run_id, thread["request_id"],
                params["client_tools"] if params else [],
            )
            accepted = False
            committed = False
            dispatched = False
            rejected = False
            try:
                started = await encode_output(RunStartedEvent(
                    thread_id=run.thread_id, run_id=run.run_id, protocol_version="1.0",
                ))
                if started is not None:
                    yield started
                if terminal_input:
                    if isinstance(normalized, Rejected):
                        raise AGUIError(normalized.message or normalized.code, normalized.code)
                    direct_value = ""
                    direct_delivered = False
                    if isinstance(normalized, DirectResponse):
                        direct_value = normalized.value
                        if not isinstance(direct_value, str):
                            raise AGUIError("direct response must be text", "NOT_SUPPORTED")
                        if direct_value:
                            for event in (
                                TextMessageStartEvent(message_id=thread["request_id"], role="assistant"),
                                TextMessageContentEvent(message_id=thread["request_id"], delta=direct_value),
                                TextMessageEndEvent(message_id=thread["request_id"]),
                            ):
                                output = await encode_output(event)
                                if output is not None:
                                    direct_delivered = True
                                    yield output
                    # DirectResponse 和 Dropped 都已消费本次输入：登记客户端已发送的
                    # 消息、清空待提交的工具批，避免下一次 run 因历史不同步或
                    # pending 残留而永久失败。
                    for message in run.messages[len(thread["messages"]):]:
                        ref = {
                            "id": message.id, "role": message.role,
                            "request_id": thread["request_id"], "local": True,
                        }
                        if message.role == "tool":
                            ref["tool_call_id"] = message.tool_call_id
                        thread["messages"].append(ref)
                    # 空文本或全部被 delivery 丢弃时客户端历史里没有这条 assistant
                    # 消息；登记它会让下一次 run 触发 HISTORY_MISMATCH。
                    if direct_delivered:
                        thread["messages"].append({
                            "id": thread["request_id"], "role": "assistant",
                            "request_id": thread["request_id"], "local": True,
                        })
                    thread["pending"] = []
                    db.save(principal, run.thread_id, thread)
                    output = await encode_output(RunFinishedEvent(thread_id=run.thread_id, run_id=run.run_id))
                    if output is not None:
                        yield output
                    return
                dispatched = True
                async with asyncio.timeout(config.execution_timeout):
                    async with aclosing(backend.stream(principal, thread["session_id"], thread["request_id"], params)) as stream:
                        terminal = None
                        async for payload in stream:
                            if payload.get("event_type") == EXECUTION_STATUS:
                                state = execution_state(payload, thread["request_id"])
                                if state == "rejected" and not accepted:
                                    rejected = True
                                    raise AGUIError("AgentServer rejected the input", "INPUT_REJECTED", 502)
                                if state == "accepted":
                                    if accepted:
                                        raise AGUIError("duplicate input receipt", "HOST_PROTOCOL_ERROR", 502)
                                    accepted = True
                                    thread["messages"].extend(added)
                                    thread["pending"] = []
                                    db.save(principal, run.thread_id, thread)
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
                        db.save(principal, run.thread_id, thread)
                        committed = True
                        output = await encode_output(terminal)
                        if output is not None:
                            yield output
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if isinstance(exc, TimeoutError):
                    exc = AGUIError("execution timed out", "EXECUTION_TIMEOUT", 504)
                logger.warning("AG-UI execution failed request_id=%s code=%s", thread["request_id"], getattr(exc, "code", "INTERNAL_ERROR"))
                try:
                    output = await encode_output(RunErrorEvent(
                        message=str(exc) if isinstance(exc, AGUIError) else "Gateway execution failed",
                        code=exc.code if isinstance(exc, AGUIError) else "INTERNAL_ERROR",
                    ))
                except Exception:
                    logger.warning("AG-UI error frame encoding failed request_id=%s", thread["request_id"])
                    output = None
                if output is not None:
                    yield output
            finally:
                # Shield cleanup from Starlette's disconnect cancellation scope.
                # The persistent claim remains held if targeted cancel fails.
                with anyio.CancelScope(shield=True):
                    release = committed or not dispatched or rejected
                    if dispatched and not committed and not rejected:
                        thread["blocked"] = True
                        try:
                            release = await asyncio.wait_for(
                                backend.cancel(principal, thread["session_id"], thread["request_id"]),
                                timeout=config.cancel_timeout,
                            )
                        except Exception:
                            logger.warning("AG-UI cancellation unconfirmed request_id=%s", thread["request_id"])
                    db.save(principal, run.thread_id, thread, release=release)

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
                            db.save(principal, run.thread_id, thread, release=True)

        return RunResponse(events(), media_type=encoder.get_content_type(), headers=headers)
