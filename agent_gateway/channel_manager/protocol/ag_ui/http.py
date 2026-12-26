"""AG-UI endpoint on the existing WebChannel HTTP service."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable
from contextlib import aclosing
from copy import deepcopy
from dataclasses import dataclass, replace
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
from agent_gateway.enterprise.user_plane_auth.enabled import user_plane_enabled
from agent_gateway.extensions_v2.business_models import (
    AdmissionInput, Admitted, AnonymousPrincipal, BoundSession, BusinessContext,
    DeliveryInput, DeliveryPlan, DirectResponse, Dropped, IdentityInput, NormalizeInput, NormalizeResult,
    ProjectInput, ProjectedFrames, ProtocolFrame, RecipientSpec, Rejected, ResolvedPrincipal,
    SessionBindInput,
)
from agent_gateway.extensions_v2.business_runtime import invoke_business
from .adapter import assemble_input, input_message, normalize_input, validate_run
from .backend import DispatchRejected, E2ABackend, cancelled_before_dispatch
from .events import EXECUTION_STATUS, EventMapper, execution_state
from .identity import AgUIIdentity, resolve_enterprise_identity
from .store import AGUIError, Claim, SqliteThreadStore, ThreadKey, ThreadStore, ThreadStoreProtocol

logger = logging.getLogger(__name__)
RUN_PATH = "/api/ag-ui/run"
MAX_BODY_BYTES = 2 * 1024 * 1024
ANONYMOUS_PRINCIPAL = "anonymous"
_T = TypeVar("_T")
# Host interactions EventMapper.consume() rejects. A delivery decision must never
# suppress them, so this mirror of events.py keeps those host facts reachable.
# A tuple keeps membership hashable-free: a malformed host event_type stays safe.
UNSUPPORTED_HOST_INTERACTIONS = (
    "chat.ask_user", "chat.ask_user_question", "chat.confirm", "chat.permission",
    "chat.interrupt", "plan.approval_required", "ask_user", "confirm", "permission",
    "interrupt",
)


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
            # On Python 3.11+, cancelling asyncio.wait() leaves the writer running.
            # Awaiting task directly here would forward a second cancellation to it.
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


def _checked(result: Any) -> Any:
    if isinstance(result, Rejected):
        status = 401 if result.code == "UNAUTHORIZED" else 500 if result.code == "INTERNAL_ERROR" else 403
        raise AGUIError(result.message or result.code, result.code, status)
    return result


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


async def _read_body(request: Request) -> bytearray:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            raise AGUIError("request body is too large", "BODY_TOO_LARGE", 413)
    return body


async def _enterprise_run(request: Request, bound_user: str | None) -> tuple[AgUIIdentity, RunAgentInput]:
    """Reconcile top-level user_id, group_id and bot_id before parsing the AG-UI input.

    The user-plane gate checks the original declarations against the headers,
    query and platform session. Strip them and the untrusted gateway_id before
    RunAgentInput validation. Only the verified identity determines routing.
    """
    if request.headers.get("cookie") and not request.headers.get("authorization"):
        # A cookie must not turn a cross-site simple form POST into an execution.
        if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise AGUIError("Expected application/json", "INVALID_CONTENT_TYPE", 415)
    body = await _read_body(request)
    try:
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


async def _admit(verified: str | AgUIIdentity | None) -> tuple[str | AgUIIdentity, BusinessContext]:
    """Extensions can deny a platform identity, but cannot change its routing scope."""
    context = BusinessContext("ag-ui", "http")
    if isinstance(verified, AgUIIdentity):
        context = replace(
            context, principal_id=verified.user_id, tenant_id=verified.group_id,
            provenance="authenticated", attributes={"bot_id": verified.bot_id},
        )
        authenticated = ResolvedPrincipal(verified.user_id, verified.group_id, "authenticated", context.attributes)
    elif verified is not None:
        authenticated = ResolvedPrincipal(verified, provenance="authenticated")
    else:
        authenticated = AnonymousPrincipal()
    hint = {}
    if isinstance(authenticated, ResolvedPrincipal):
        hint["authenticated"] = {"principal_id": authenticated.principal_id, "provenance": "authenticated"}
    identity_input = IdentityInput(context, "ag-ui", hint=hint)

    async def native(value):
        if value.provider != identity_input.provider or value.hint != identity_input.hint:
            return Rejected("NOT_SUPPORTED", "native AG-UI identity does not support input changes")
        return authenticated

    identity = _checked(await invoke_business("gateway.identity_resolve", identity_input, native))
    if isinstance(verified, AgUIIdentity):
        if (not isinstance(identity, ResolvedPrincipal) or identity.principal_id != verified.user_id
                or identity.tenant_id != verified.group_id
                or identity.attributes.get("bot_id", verified.bot_id) != verified.bot_id):
            raise AGUIError("enterprise identity cannot be replaced", "FORBIDDEN", 403)
        principal = verified
        context = replace(context, phase="run", attributes={**identity.attributes, "bot_id": verified.bot_id})
    else:
        resolved = isinstance(identity, ResolvedPrincipal)
        principal = identity.principal_id if resolved else ANONYMOUS_PRINCIPAL
        context = BusinessContext(
            "ag-ui", "run", principal_id=principal, tenant_id=identity.tenant_id if resolved else None,
            provenance=identity.provenance if resolved else "anonymous", attributes=identity.attributes,
        )

    async def admit(value):
        return Admitted()

    admission = _checked(await invoke_business(
        "gateway.admission_decide", AdmissionInput(context, "run"), admit,
    ))
    if (isinstance(verified, AgUIIdentity)
            and admission.attributes.get("bot_id", verified.bot_id) != verified.bot_id):
        raise AGUIError("enterprise agent cannot be replaced", "FORBIDDEN", 403)
    return principal, replace(context, attributes={**context.attributes, **admission.attributes})


async def _normalize_run(
    run: RunAgentInput, claim: Claim, context: BusinessContext,
) -> tuple[NormalizeResult, dict[str, Any] | None, list[dict[str, str]]]:
    thread = claim.snapshot

    async def native(value):
        return normalize_input(value.message, thread)

    normalized = await invoke_business(
        "gateway.message_normalize", NormalizeInput(context, input_message(run)), native,
    )
    terminal = isinstance(normalized, (DirectResponse, Dropped, Rejected))
    # A local response cannot settle an outstanding host interrupt.
    if terminal and thread["pending"]:
        raise AGUIError(
            "short-circuited runs cannot consume pending tool results", "TOOL_RESULTS_MISMATCH", 409,
        )
    # Takeovers can skip native(), so always check the original history and tool batch.
    normalize_input(input_message(run), thread)
    if terminal:
        return normalized, None, []
    params, added = assemble_input(run, {**thread, "request_id": claim.request_id}, normalized)
    return normalized, params, added


def _verify_history(thread: dict, records: list[dict]) -> None:
    # A user and an assistant can share a request ID. Tool results refer to a call instead.
    available: set[tuple[str, str]] = set()
    other_keys: list[tuple[str, Any]] = []
    has_records = False
    for record in records:
        if not isinstance(record, dict):
            continue
        has_records = True
        role = record.get("role")
        if role == "tool":
            identity = record.get("tool_call_id")
            if identity is None:
                continue
        elif role in ("user", "assistant"):
            if role == "assistant" and record.get("event_type") not in (
                "chat.final", "chat.tool_call", "chat.client_tool_request",
            ):
                continue
            identity = record.get("request_id")
        else:
            continue
        if isinstance(identity, str):
            available.add((role, identity))
        else:
            # Preserve equality matching for non-string JSON values, including lists and objects.
            other_keys.append((role, identity))

    for message in thread["messages"]:
        if message.get("local"):
            # 扩展短路产生的输入/回复没有下发宿主，不能要求宿主历史中出现。
            continue
        if has_records:
            role = message["role"]
            identity = message["request_id"] if role in ("user", "assistant") else message.get("tool_call_id")
            keys = available if isinstance(role, str) and isinstance(identity, str) else other_keys
            if (role, identity) in keys:
                continue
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
        if db is not None:
            return db
        # WebChannel prepares its store before listening. Standalone apps may omit it.
        ready_store = getattr(app.state, "ag_ui_store", None)
        if ready_store is not None:
            return ready_store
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
            bound_user = await _handshake_user(channel, request)
            if user_plane_enabled():
                # Authorize the complete platform scope before exposing it to extensions.
                verified, run = await _enterprise_run(request, bound_user)
                validate_run(run)
                key = ThreadKey(verified.storage_principal(), run.thread_id)
                storage = await _store_io(get_store(), config.store_timeout)
                if run.messages and run.messages[-1].role == "tool":
                    # Reject unknown scopes before extensions. Only the later
                    # atomic claim can establish ownership and the pending batch.
                    try:
                        await _store_io(storage.load(key), config.store_timeout)
                    except AGUIError as exc:
                        if exc.code != "THREAD_NOT_FOUND":
                            raise
                        raise AGUIError("no matching pending tools", "TOOL_RESULTS_MISMATCH", 409) from exc
                principal, context = await _admit(verified)
            else:
                principal, context = await _admit(bound_user)
                try:
                    run = RunAgentInput.model_validate_json(await _read_body(request))
                except ValidationError as exc:
                    raise AGUIError("invalid RunAgentInput", "INVALID_INPUT", 422) from exc
                validate_run(run)
                key = ThreadKey(principal, run.thread_id)
                storage = await _store_io(get_store(), config.store_timeout)

            created_session_id = None
            normalized = None
            params = None
            added = []

            async def reserve() -> None:
                nonlocal claim
                claim = await storage.claim(key, run.run_id)

            async def prepare(session_id: str | None) -> None:
                nonlocal normalized, params, added
                if claim is None:
                    await _store_write(reserve(), config.store_timeout)
                if isinstance(principal, AgUIIdentity):
                    if not claim.snapshot["pending"] and run.messages and run.messages[-1].role == "tool":
                        raise AGUIError("no matching pending tools", "TOOL_RESULTS_MISMATCH", 409)
                    if session_id is not None and session_id != claim.snapshot["session_id"]:
                        raise AGUIError("enterprise session cannot be replaced", "FORBIDDEN", 403)
                normalized, params, added = await _normalize_run(
                    run, claim, replace(context, phase="message_normalize"),
                )

            async def bind(value: SessionBindInput) -> BoundSession:
                nonlocal created_session_id
                await prepare(value.session_id)
                current = claim.snapshot["session_id"]
                candidate = current if value.session_id is None else value.session_id
                if params is None:
                    return BoundSession(current or "")
                if candidate is None:
                    created_session_id = await backend.create(principal, claim.snapshot["create_token"])
                    return BoundSession(created_session_id, created=True)
                return BoundSession(candidate)

            # Keep the candidate out of the snapshot until the entire binding
            # chain returns. A handler may reject or replace the result of next().
            selected = None
            try:
                bound = _checked(await invoke_business(
                    "gateway.session_bind_decide",
                    SessionBindInput(context, "thread", metadata={"thread_id": run.thread_id, "run_id": run.run_id}),
                    bind,
                ))
                if normalized is None:
                    # A takeover can skip native binding but still needs a local claim.
                    await prepare(bound.session_id)
                thread = claim.snapshot
                terminal_input = params is None
                if not terminal_input:
                    if not isinstance(bound.session_id, str) or not bound.session_id.strip():
                        raise AGUIError("invalid session binding", "INVALID_BINDING", 502)
                    if (isinstance(principal, AgUIIdentity)
                            and bound.session_id != (created_session_id or thread["session_id"])):
                        raise AGUIError("enterprise session cannot be replaced", "FORBIDDEN", 403)
                    if thread["messages"] and bound.session_id != created_session_id:
                        _verify_history(thread, await backend.history(principal, bound.session_id))
                    selected = bound.session_id
            finally:
                if created_session_id is not None and created_session_id != selected:
                    with anyio.move_on_after(config.cancel_timeout, shield=True):
                        try:
                            await backend.delete(principal, created_session_id)
                        except Exception as exc:
                            logger.warning("AG-UI unused session cleanup failed error=%s", type(exc).__name__)
            if selected is not None and selected != thread["session_id"]:
                thread["session_id"] = selected
                await save()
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
        projection_context = replace(context, phase="event_project")
        delivery_context = replace(context, phase="delivery_decide")

        async def delivery(event: str, payload: dict[str, Any],
                           options: dict[str, Any] | None = None) -> bool:
            """Decide whether one outbound unit may be delivered to the client.

            The boundary speaks a single vocabulary: ``event`` is always a host
            event name and ``payload`` always keeps the host payload shape. Frames
            the gateway synthesizes itself (a DirectResponse text message) are
            reported as ``chat.final`` and name the single AG-UI frame the decision
            covers in ``options["frame_types"]``, so extensions never see AG-UI
            event names or AG-UI payload shapes here. Only ``targets`` may be
            changed: an extension that rewrites ``event`` or ``payload`` is
            rejected instead of being silently ignored.

            ``DeliveryPlan.deduplication_key`` is not consumed: the gateway does
            not deduplicate deliveries.

            Args:
                event: Host event name of the payload.
                payload: Host payload of that event.
                options: Boundary options; only ``frame_types`` is set today.

            Returns:
                True when the payload may be delivered.

            Raises:
                AGUIError: The decision rejects the run, or asks for a plan this
                    boundary cannot honour.
            """

            async def native(value):
                if value.event != event or value.payload != payload:
                    return Rejected(
                        "NOT_SUPPORTED",
                        "native AG-UI delivery does not support event or payload changes",
                    )
                return DeliveryPlan(value.targets)

            decision = await invoke_business(
                "gateway.delivery_decide",
                DeliveryInput(delivery_context, event, payload, (recipient,), options or {}), native,
            )
            if isinstance(decision, Rejected):
                raise AGUIError(decision.message or decision.code, decision.code)
            if isinstance(decision, Dropped):
                return False
            # invoke_business converges every result onto DeliveryPlan, Dropped or
            # Rejected; validate_result only checks the type, never the targets.
            targets = decision.targets
            if not isinstance(targets, tuple) or any(
                    not isinstance(target, RecipientSpec) for target in targets):
                raise AGUIError("invalid AG-UI delivery targets", "NOT_SUPPORTED", 502)
            if not targets:
                return False
            if targets != (recipient,):
                raise AGUIError("AG-UI response cannot deliver to another recipient", "NOT_SUPPORTED", 502)
            return True

        def is_terminal_payload(payload: dict[str, Any]) -> bool:
            """Report whether the payload carries the execution outcome.

            Only the execution outcome ends the stream. A ``chat.final`` that
            projects to zero frames is a legal host repetition, not a failure.
            """
            return (
                payload.get("event_type") == EXECUTION_STATUS
                and payload.get("state") in {"completed", "waiting_client_tools"}
            )

        def is_undroppable_payload(payload: dict[str, Any]) -> bool:
            """Report whether a delivery decision must never suppress this payload.

            Mirrors ``EventMapper.consume``: payloads that record mapper state or
            whose projection reports a host failure are host facts, so dropping
            them would fork the thread from the host or hide the failure.
            """
            event_type = payload.get("event_type")
            if event_type == EXECUTION_STATUS or event_type in (
                    "chat.client_tool_request", "chat.error", "runtime.error"):
                return True
            if not event_type and payload.get("error"):
                return True
            return event_type in UNSUPPORTED_HOST_INTERACTIONS or bool(payload.get("interrupts"))

        async def project(mapper: EventMapper, payload: dict[str, Any]) -> list[BaseEvent]:
            event_name = str(payload.get("event_type", ""))
            if not await delivery(event_name, payload):
                if is_terminal_payload(payload):
                    raise AGUIError("terminal execution frame cannot be dropped", "INVALID_PROJECTION", 502)
                if is_undroppable_payload(payload):
                    raise AGUIError("host fact cannot be dropped", "INVALID_PROJECTION", 502)
                # A delivery drop must not hide a native projection protocol
                # error: preview the payload against the mapper and only keep
                # the original mapper when native would accept it.
                mapper.preview(deepcopy(payload))
                return []
            async def native(value):
                return ProjectedFrames(tuple(
                    ProtocolFrame(event.type, event) for event in mapper.preview(deepcopy(value.payload))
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
                return []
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
                return []
            mapper.accept_frames(frames, payload)
            return frames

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
                # Lifecycle frames are protocol-mandatory: no delivery decision runs for them.
                yield encoder.encode(RunStartedEvent(
                    thread_id=run.thread_id, run_id=run.run_id, protocol_version="1.0",
                ))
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
                            frames = (
                                TextMessageStartEvent(message_id=claim.request_id, role="assistant"),
                                TextMessageContentEvent(message_id=claim.request_id, delta=direct_value),
                                TextMessageEndEvent(message_id=claim.request_id),
                            )
                            # AG-UI pairs these three frames into one assistant message:
                            # collect a decision per frame before sending anything and
                            # deliver the message only when every frame is allowed, so a
                            # client never receives an orphaned frame.
                            direct_payload = {"event_type": "chat.final", "content": direct_value}
                            decisions = []
                            for frame in frames:
                                decisions.append(await delivery("chat.final", direct_payload, {
                                    "frame_types": (str(getattr(frame.type, "value", frame.type)),),
                                }))
                            direct_delivered = all(decisions)
                            if direct_delivered:
                                for event in frames:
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
                    # 空文本或全部被 delivery 丢弃时客户端历史里没有这条 assistant
                    # 消息；登记它会让下一次 run 触发 HISTORY_MISMATCH。
                    if direct_delivered:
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
                            projected = await project(mapper, payload)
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
                try:
                    error_frame = encoder.encode(RunErrorEvent(
                        message=str(exc) if isinstance(exc, AGUIError) else "Gateway execution failed",
                        code=exc.code if isinstance(exc, AGUIError) else "INTERNAL_ERROR",
                    ))
                except Exception:
                    # Abort the response instead of ending the stream silently:
                    # a client waiting for a terminal frame must not hang.
                    logger.warning("AG-UI error frame encoding failed request_id=%s", claim.request_id)
                    raise
                yield error_frame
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
