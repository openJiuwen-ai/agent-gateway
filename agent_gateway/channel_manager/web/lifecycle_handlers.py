"""Gateway lifecycle orchestration: archive checks state; deletion stops work."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, NamedTuple

from e2a.message import ReqMethod

from agent_gateway.routing.agent_client import DuplicateRequestIdError
from agent_gateway.routing.e2a_proxy import fetch_agent_unary
from agent_gateway.common.request_identity import apply_routing_metadata
from agent_gateway.telemetry import unsampled_background_trace


_SESSION_TARGET_METHODS = frozenset({"session.archive", "session.unarchive", "session.delete"})

# An accepted deletion may still be finalizing on the AgentServer. The watcher
# keeps polling for that Session until the completion event arrives, bounded by
# this deadline so a lost event cannot pin the watcher forever.
_PENDING_DELETE_TIMEOUT_SECONDS = 300.0

# 停机等待生命周期轮询任务退出的上限（秒）。超时后记录未结束任务并继续停机，
# 避免不响应取消的轮询把 channel/server 的 stop() 永久挂起。
_LIFECYCLE_WATCH_STOP_TIMEOUT_SECONDS = 5.0


def release_session_context_hook(resolve_message_handler):
    """Build the ``on_session_deleted`` hook that frees per-session context.

    The handler keeps the last user query and last human originator per
    Session so follow-up RPCs can be attributed. A deleted Session never comes
    back, so those entries are released at the same moment the deletion is
    confirmed.
    """

    async def hook(_project_id, session_id):
        handler = resolve_message_handler()
        forget = getattr(handler, "forget_session_context", None)
        if callable(forget):
            forget(session_id)

    return hook


def compose_session_deleted_hooks(*hooks):
    """Compose one or more ``(project_id, session_id)`` deletion hooks.

    A hook may receive the same Session more than once: an immediate RPC
    confirmation and a later lifecycle poll can both observe the deletion.
    Implementations must therefore be idempotent.
    """
    active = [hook for hook in hooks if callable(hook)]
    if not active:
        return None
    if len(active) == 1:
        return active[0]

    async def combined(project_id, session_id):
        for hook in active:
            try:
                await hook(project_id, session_id)
            except Exception:
                logging.getLogger(__name__).warning(
                    "session deletion follow-up failed", exc_info=True
                )

    return combined


def _session_target_error(method: str, params: dict) -> str | None:
    """Validate Session targets. They come only from params: channels fill the
    handler's session_id argument with a request-scoped fallback.

    ``session_ids`` takes precedence. Clients such as the TUI attach their active
    Session as ``session_id`` to every request, so beside ``session_ids`` it is
    context, not a target, and is not validated.
    """
    if method not in _SESSION_TARGET_METHODS:
        return None
    if "session_ids" in params:
        ids = params["session_ids"]
        if not (isinstance(ids, list) and 1 <= len(ids) <= 100):
            return "session_ids must contain 1 to 100 IDs"
        if not all(isinstance(sid, str) and sid.strip() for sid in ids):
            return "invalid resource ID"
        if any(sid.strip().startswith("shared_user_") for sid in ids):
            return "internal route is not a session"
        return None
    if "session_id" not in params:
        return "session_id is required" if method == "session.delete" else "session_ids is required"
    single = params["session_id"]
    if not (isinstance(single, str) and single.strip()):
        return "invalid session_id"
    if single.strip().startswith("shared_user_"):
        return "internal route is not a session"
    return None


def _lifecycle_item_pending(item: dict) -> bool:
    return bool(
        item.get("finalizing")
        or item.get("stop_pending")
        or (item.get("accepted") and item.get("finalizing") is not False)
    )


def _session_delete_succeeded(result: dict) -> bool:
    # AgentServer may omit `deleted` on a successful Session deletion.
    return bool(result.get("ok", True)) and result.get("deleted") is not False


class _ParsedEntry(NamedTuple):
    """``_lifecycle_entry`` 的解析产物。

    字段名即契约：消费点（:173 的 changed 判断、主循环）一律用属性访问 /
    命名解包，禁止裸下标——7 个位置、两类消费点，插入或调序字段时裸下标
    会静默错绑（相邻的 resource_id 与 revision 类型恰好兼容，不会立刻炸）。
    """

    event: str
    payload: dict
    resource_id: str
    revision: int
    kind: str | None
    completed: bool
    result: dict


def _lifecycle_entry(entry) -> _ParsedEntry | None:
    """解析服务端 ``project.lifecycle`` 事件条目，畸形条目返回 None。

    events 来自跨进程 RPC，字段可能缺失或类型不符（服务端版本 skew、字段更名）。
    watch() 的轮询没有游标、异常只被 debug 级 except 捕获并整批放弃——单条畸形
    条目若在这里打穿，其后全部合法事件会每 2 秒重复丢失（poison-pill），前端
    表现为会话状态永久卡死且无 error 日志。所有字段读取集中在此处校验。
    """
    if not isinstance(entry, dict):
        return None
    event = entry.get("event")
    payload = entry.get("payload")
    if not isinstance(event, str) or not isinstance(payload, dict):
        return None
    resource_id = payload.get("resource_id")
    revision = payload.get("revision")
    if not isinstance(resource_id, str) or not resource_id:
        return None
    # revision 是去重与投递序的依据，非整值无法安全归一，硬拒整条事件；
    # 但整值浮点（如 3.0，服务端序列化差异）与 int 同口径接受，
    # 对齐 #571 _read_non_negative_int 的处理，避免与 kind 的归一口径不对称
    if isinstance(revision, bool):
        return None
    if isinstance(revision, float) and revision.is_integer():
        revision = int(revision)
    elif not isinstance(revision, int):
        return None
    result = entry.get("result")
    if not isinstance(result, dict):
        result = {}
    # kind 非 str（如 list/dict）时，成员判断 kind in {...} 与 {..}.get(kind)
    # 会抛 TypeError: unhashable type——同样打穿整批轮询；归一为 None 走
    # "未知 kind" 兜底路径
    kind = entry.get("kind")
    if not isinstance(kind, str):
        kind = None
    completed = bool(entry.get("completed")) and not _lifecycle_item_pending(result)
    return _ParsedEntry(
        event=event,
        payload=payload,
        resource_id=resource_id,
        revision=revision,
        kind=kind,
        completed=completed,
        result=result,
    )


def _audit_session_delete(
    *,
    success: bool,
    user_id: Any,
    session_id: str,
    request_id: Any,
    message: str,
) -> None:
    """删自己的会话记 UA；归属失败、不存在或存储异常记 EVT。"""
    try:
        from agent_gateway.enterprise.capabilities.audit.audit_emit import (
            emit_audit_evt,
            emit_audit_ua,
        )

        fields = {
            "UID": str(user_id or "").strip() or "-",
            "session_id": session_id,
            "request_id": str(request_id or ""),
            "MSG": message,
        }
        if success:
            emit_audit_ua(
                SUBMDL="gateway", PROC="session_delete", UA="session_delete", **fields,
            )
        else:
            emit_audit_evt(
                SUBMDL="gateway", PROC="session_delete", EVT="session_delete", **fields,
            )
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).debug("session_delete audit skipped", exc_info=True)


def _audit_session_delete_outcome(
    *,
    ok: bool,
    payload: Any,
    user_id: Any,
    session_id: str,
    request_id: Any,
) -> None:
    body = payload if isinstance(payload, dict) else {}
    results = body.get("results")
    if isinstance(results, list):
        for item in results:
            if not isinstance(item, dict):
                continue
            _audit_session_delete(
                success=bool(item.get("ok", True)),
                user_id=user_id,
                session_id=str(item.get("session_id") or session_id),
                request_id=request_id,
                message="deleted" if item.get("ok", True) else str(
                    item.get("error") or item.get("code") or "ownership_denied_or_missing"
                ),
            )
        return
    _audit_session_delete(
        success=bool(ok),
        user_id=user_id,
        session_id=str(body.get("session_id") or session_id),
        request_id=request_id,
        message="deleted" if ok else str(
            body.get("error") or body.get("code") or "ownership_denied_or_missing"
        ),
    )


def register_lifecycle_handlers(
    channel, resolve_client, resolve_cron, on_session_deleted=None, *, register_method=None,
    clients_for_user=None, session_event_clients=None, project_ids_for_client=None,
):
    """Register lifecycle RPCs and polling.

    TUI hooks: ``clients_for_user(user_id)`` lists connections;
    ``session_event_clients(user_id, session_id)`` lists windows bound to a
    Session; ``project_ids_for_client(user_id, ws, *, refresh=True)`` resolves a
    window's projects, and makes project events replay once per connection. The
    watcher passes ``refresh=False`` when nothing forces a new lookup.
    """
    watchers = {}
    # Last connection seen per scope: the watcher keeps polling a pending
    # deletion after every client of that scope disconnected.
    watcher_contexts = {}
    # scope -> {session_id: (project_id, deadline)} for accepted deletions that
    # the AgentServer has not finished yet.
    pending_deletes = {}

    async def call(method, params, session_id, user_id, ws=None):
        routing = getattr(ws, "_web_routing", None)
        metadata = apply_routing_metadata(None, routing) if isinstance(routing, dict) else None
        return await fetch_agent_unary(
            agent_client=resolve_client(),
            req_method=ReqMethod(method),
            params=params,
            session_id=session_id,
            user_id=user_id,
            channel_id=channel.channel_id,
            timeout_seconds=120,
            metadata=metadata,
        )

    def scope_key(user_id, ws=None):
        routing = getattr(ws, "_web_routing", None) or {}
        return (
            str(user_id or ""),
            str(routing.get("group_id") or ""),
            str(routing.get("bot_id") or ""),
            str(routing.get("gateway_id") or ""),
        )

    def scoped_clients(user_id, scope):
        if clients_for_user is not None:
            return [ws for ws in clients_for_user(user_id) if scope_key(user_id, ws) == scope]
        return [
            ws
            for ws in getattr(channel, "clients", None) or ()
            if scope_key(channel.connection_user_id(ws), ws) == scope
        ]

    async def notify_session_deleted(project_id, session_id):
        if on_session_deleted is None:
            return
        try:
            await on_session_deleted(project_id, session_id)
        except Exception:
            logging.getLogger(__name__).warning(
                "session deletion follow-up failed", exc_info=True
            )

    def discard_pending_delete(scope, session_id):
        pending = pending_deletes.get(scope)
        if not pending:
            return
        pending.pop(session_id, None)
        if not pending:
            pending_deletes.pop(scope, None)

    async def expire_pending_deletes(scope):
        pending = pending_deletes.get(scope)
        if not pending:
            return
        now = time.monotonic()
        expired = [
            (session_id, project_id)
            for session_id, (project_id, expires_at) in pending.items()
            if expires_at <= now
        ]
        if not expired:
            return
        for session_id, _ in expired:
            discard_pending_delete(scope, session_id)
        for session_id, project_id in expired:
            try:
                mark_sessions_idle([session_id])
            except Exception:
                logging.getLogger(__name__).warning(
                    "session idle marking failed", exc_info=True
                )
            await notify_session_deleted(project_id, session_id)
        logging.getLogger(__name__).warning(
            "session deletion completion timed out; released %d session context(s)",
            len(expired),
        )

    async def watch(user_id, scope, watch_ws):
        revisions = {}
        # Per-recipient replay state: (id(ws), event, resource) -> (ws, revision).
        # Holding ws keeps a new socket that reuses its id() from inheriting it.
        delivered = {}
        polled = []  # Windows whose project membership the previous poll resolved.
        first = True
        while True:
            try:
                await expire_pending_deletes(scope)
            except Exception:
                # A follow-up failure must not kill the only poller for this scope.
                logging.getLogger(__name__).warning(
                    "pending session deletion expiry failed", exc_info=True
                )
            clients = scoped_clients(user_id, scope)
            polled_deletes = pending_deletes.get(scope, {}).copy()
            if not clients and not polled_deletes:
                return
            poll_ws = clients[0] if clients else watcher_contexts.get(scope) or watch_ws
            if poll_ws is None:
                return
            live = {id(ws) for ws in clients}
            delivered = {key: value for key, value in delivered.items() if key[0] in live}
            try:
                with unsampled_background_trace("gw.project.lifecycle.poll", channel=channel.channel_id):
                    ok, response = await call(
                        "project.lifecycle", {"events": True}, None, user_id, poll_ws
                    )
                if ok:
                    # A connection may join or disconnect while the poll is in flight.
                    clients = scoped_clients(user_id, scope)
                    generations = {id(ws): getattr(ws, "_lifecycle_binding_generation", 0) for ws in clients}
                    # Resolve once per poll, including empty snapshots, so a deleted
                    # Session can retain its last known project binding. Only a new
                    # project revision or a window new to this watcher forces a
                    # lookup; otherwise the hook may answer from its cache.
                    parsed_events = []
                    for item in response.get("events", []):
                        fields = _lifecycle_entry(item)
                        if fields is None:
                            # 只记字段摘要，不落全量 payload（可能含用户数据）
                            logging.getLogger(__name__).warning(
                                "lifecycle polling skipped malformed event entry: "
                                "event=%r kind=%r payload_type=%s",
                                item.get("event") if isinstance(item, dict) else None,
                                item.get("kind") if isinstance(item, dict) else None,
                                type(item.get("payload")).__name__ if isinstance(item, dict) else type(item).__name__,
                            )
                            continue
                        parsed_events.append(fields)
                    client_projects = None
                    if project_ids_for_client is not None:
                        changed = any(
                            e.event.startswith("project.")
                            and e.revision > revisions.get((e.event, e.resource_id), -1)
                            for e in parsed_events
                        )
                        client_projects = list(zip(clients, await asyncio.gather(*(
                            project_ids_for_client(
                                user_id, ws, refresh=changed or all(ws is not seen for seen in polled),
                            )
                            for ws in clients
                        ))))
                        polled = clients
                    for event, payload, resource_id, revision, kind, completed, result in parsed_events:
                        key = (event, resource_id)
                        previous = revisions.get(key, -1)
                        if revision < previous:
                            continue
                        session_event = event.startswith("session.")
                        confirmed = completed
                        tracked = None
                        if completed and session_event and kind == "delete":
                            # A retry accepted during this poll needs a fresh snapshot.
                            tracked = pending_deletes.get(scope, {}).get(resource_id)
                            if tracked is not polled_deletes.get(resource_id):
                                continue
                            confirmed = _session_delete_succeeded(result)
                        revisions[key] = revision
                        scoped_project = client_projects is not None and event.startswith("project.")
                        recipient_scoped = scoped_project or (
                            session_event_clients is not None
                            and session_event
                            and payload.get("execution_blocked")
                        )
                        if confirmed and session_event and kind in {"archive", "delete"} and revision > previous:
                            mark_sessions_idle([resource_id])
                        # The first snapshot may precede the RPC reply. Reconcile an
                        # equal revision too, but never time out a terminal failure.
                        if tracked is not None:
                            discard_pending_delete(scope, resource_id)
                            if confirmed:
                                project_id = str(payload.get("project_id") or tracked[0])
                                await notify_session_deleted(project_id, resource_id)
                        if not recipient_scoped and (first or revision <= previous):
                            continue
                        if scoped_project:
                            # project_id 为 list/dict 时 in ids（集合）抛 TypeError
                            project_id = payload.get("project_id")
                            recipients = [
                                ws for ws, ids in client_projects
                                if isinstance(project_id, str) and project_id in ids
                            ]
                        elif session_event_clients is not None and session_event:
                            recipients = session_event_clients(user_id, resource_id)
                        else:
                            recipients = clients
                        # completion notice 的 kind 映射在收件人循环外算一次：
                        # 未知 kind 只跳过 completion notice 本身，绝不能
                        # break/continue 打断循环——尾部 delivered 记账缺失会让
                        # 收件级路径每 2s 重复投递同一事件、后续收件人永久漏投
                        completion_suffix = None
                        if confirmed and not (
                            kind == "delete"
                            and event.startswith("project.")
                            and not result.get("deleted")
                        ):
                            completion_suffix = {
                                "archive": "archived",
                                "unarchive": "unarchived",
                                "delete": "deleted",
                            }.get(kind)
                            if completion_suffix is None:
                                logging.getLogger(__name__).warning(
                                    "lifecycle polling: unknown completed kind %r, skip completion notice",
                                    kind,
                                )
                        for ws in recipients:
                            if scope_key(user_id, ws) != scope or getattr(ws, "closed", False):
                                continue
                            generation = generations.get(id(ws))
                            seen_ws, seen_revision = delivered.get((id(ws), *key), (None, -1))
                            if recipient_scoped and (
                                getattr(ws, "_lifecycle_binding_generation", 0) != generation
                                or (seen_ws is ws and revision <= seen_revision)
                            ):
                                continue
                            await channel.send_event(ws, event, payload)
                            # A rebind during the send voids this delivery; it retries next poll.
                            if recipient_scoped and getattr(ws, "_lifecycle_binding_generation", 0) != generation:
                                continue
                            if completion_suffix is not None:
                                await channel.send_event(
                                    ws,
                                    event.split(".")[0] + "." + completion_suffix,
                                    {
                                        **result,
                                        "project_id": payload.get("project_id"),
                                    },
                                )
                            if recipient_scoped:
                                delivered[(id(ws), *key)] = (ws, revision)
                    first = False
            except DuplicateRequestIdError:
                # request_id 撞号说明 id 生成器出了问题（或同一连接上请求串行
                # 堆积），不是"服务暂不可用"的正常抖动，必须可见。
                logging.getLogger(__name__).warning(
                    "lifecycle event polling dropped: duplicate request_id",
                    exc_info=True,
                )
            except Exception:
                # 后台轮询，AgentServer 短暂不可用时每 2s 都会走到这里，
                # 保持 debug，避免刷屏。
                logging.getLogger(__name__).debug(
                    "lifecycle event polling deferred", exc_info=True
                )
            await asyncio.sleep(2)

    def ensure_watch(user_id, ws=None):
        owner = scope_key(user_id, ws)
        if ws is not None:
            watcher_contexts[owner] = ws
        if owner not in watchers or watchers[owner].done():
            watchers[owner] = asyncio.create_task(
                watch(user_id, owner, watcher_contexts.get(owner)),
                name="web-lifecycle-events",
            )
            task = watchers[owner]

            def discard_context(done, owner=owner):
                if watchers.get(owner) is done:
                    watchers.pop(owner, None)
                    watcher_contexts.pop(owner, None)

            task.add_done_callback(discard_context)

    channel.ensure_lifecycle_watch = ensure_watch

    async def stop_lifecycle_watches():
        tasks = tuple(task for task in watchers.values() if not task.done())
        for task in tasks:
            task.cancel()
        if tasks:
            done, still_pending = await asyncio.wait(
                tasks, timeout=_LIFECYCLE_WATCH_STOP_TIMEOUT_SECONDS,
            )
            if done:
                # 取走已结束任务的异常，避免 "Task exception was never retrieved"。
                await asyncio.gather(*done, return_exceptions=True)
            if still_pending:
                logging.getLogger(__name__).warning(
                    "lifecycle watchers did not stop within %ss; continuing shutdown: %s",
                    _LIFECYCLE_WATCH_STOP_TIMEOUT_SECONDS,
                    sorted(task.get_name() for task in still_pending),
                )
        watchers.clear()
        watcher_contexts.clear()
        pending_deletes.clear()

    channel.stop_lifecycle_watches = stop_lifecycle_watches

    def record_session_results(payload: dict, *, scope, deleting: bool) -> list[dict]:
        """Register pending deletes before any follow-up awaits; return completed items only."""
        results = payload.get("results")
        items = results if isinstance(results, list) else [payload]
        completed = []
        for item in items:
            if not isinstance(item, dict) or not item.get("session_id") or not item.get("ok", True):
                continue
            session_id = str(item["session_id"])
            if _lifecycle_item_pending(item):
                if deleting and on_session_deleted is not None:
                    pending_deletes.setdefault(scope, {})[session_id] = (
                        str(item.get("project_id") or ""),
                        time.monotonic() + _PENDING_DELETE_TIMEOUT_SECONDS,
                    )
                continue
            if deleting:
                if not _session_delete_succeeded(item):
                    continue
                discard_pending_delete(scope, session_id)
            completed.append(item)
        return completed

    def mark_sessions_idle(session_ids: list[str]) -> None:
        """Clear the cached busy flag for Sessions a lifecycle action stopped.

        Archive/delete stop runtime work in the AgentServer without emitting
        ``chat.processing_status(false)``.  Without this, a later
        ``session.get_metadata`` (for example after unarchive) would report a
        stopped Session as still processing.
        """
        clear = getattr(channel, "clear_session_busy", None)
        if not callable(clear):
            return
        for sid in dict.fromkeys(session_ids):
            clear(sid)

    def handler(method):
        deleting = method in {"session.delete", "project.sessions.delete_archived"}
        closing = deleting or method in {"session.archive", "project.sessions.archive"}

        async def handle(ws, req_id, params, session_id, user_id=None):
            ensure_watch(user_id, ws)
            if not isinstance(params, dict):
                await channel.send_response(
                    ws,
                    req_id,
                    ok=False,
                    error="params must be object",
                    code="BAD_REQUEST",
                )
                return
            error = _session_target_error(method, params)
            if error is not None:
                await channel.send_response(ws, req_id, ok=False, error=error, code="BAD_REQUEST")
                return
            # Browser callers cannot inject internal stage acknowledgements.
            public = {}
            for k, v in params.items():
                if k not in {
                    "_lifecycle_stage",
                    "operation_id",
                    "generation",
                    "stopped_cron_jobs",
                    "deleted_cron_jobs",
                    "completed_cron_job_ids",
                }:
                    public[k] = v
            if method in _SESSION_TARGET_METHODS and "session_ids" in public:
                # Never forward an accompanying session_id: AgentServer adds it
                # to the delete targets, and it is the caller's active Session.
                public.pop("session_id", None)
            elif method in {"session.archive", "session.unarchive"} and "session_id" in public:
                # AgentServer takes the batch field, even for one Session.
                public["session_ids"] = [public.pop("session_id")]
            if project_ids_for_client is not None and deleting:
                # Capture membership before deletion removes the metadata; a new
                # Session may not have existed when its window was bound. This is
                # context for later events: a failed lookup must not stop the deletion.
                for failure in await asyncio.gather(*(
                    project_ids_for_client(user_id, client_ws)
                    for client_ws in scoped_clients(user_id, scope_key(user_id, ws))
                ), return_exceptions=True):
                    if isinstance(failure, Exception):
                        logging.getLogger(__name__).warning(
                            "project membership lookup before %s failed", method, exc_info=failure
                        )
            if method == "session.delete":
                target_session = str(public.get("session_id") or session_id or "")
                try:
                    ok, payload = await call(method, public, session_id, user_id, ws)
                except Exception as exc:
                    _audit_session_delete(
                        success=False,
                        user_id=user_id,
                        session_id=target_session,
                        request_id=req_id,
                        message=str(exc),
                    )
                    raise
                _audit_session_delete_outcome(
                    ok=ok,
                    payload=payload,
                    user_id=user_id,
                    session_id=target_session,
                    request_id=req_id,
                )
            else:
                ok, payload = await call(method, public, session_id, user_id, ws)
            completed = []
            if ok and closing:
                scope = scope_key(user_id, ws)
                completed = record_session_results(payload, scope=scope, deleting=deleting)
                if deleting:
                    if pending_deletes.get(scope):
                        ensure_watch(user_id, ws)
                    for item in completed:
                        await notify_session_deleted(str(item.get("project_id") or ""), item["session_id"])
            await channel.send_response(
                ws,
                req_id,
                ok=ok,
                payload=payload,
                error=None if ok else payload.get("error"),
                code=None if ok else payload.get("code"),
            )
            if ok and closing:
                # Acceptance does not prove that file writers have stopped.
                # Pending work keeps its busy guard until the completion poll.
                mark_sessions_idle([str(item["session_id"]) for item in completed])
            if ok and method == "session.unarchive":
                project_ids = {
                    item.get("project_id") for item in payload.get("results", [payload])
                    if item.get("ok", True) and item.get("restored") and item.get("project_id")
                }
                for client_ws in scoped_clients(user_id, scope_key(user_id, ws)):
                    generation = getattr(client_ws, "_lifecycle_binding_generation", 0)
                    try:
                        subscribed = await project_ids_for_client(user_id, client_ws) if project_ids_for_client else None
                    except Exception:
                        # The request is already answered; unknown membership gets no event.
                        logging.getLogger(__name__).warning(
                            "project membership lookup after %s failed", method, exc_info=True
                        )
                        continue
                    for project_id in project_ids:
                        if generation != getattr(client_ws, "_lifecycle_binding_generation", 0):
                            break
                        if subscribed is not None and project_id not in subscribed:
                            continue
                        try:
                            await channel.send_event(client_ws, "project.restored", {"project_id": project_id})
                        except Exception:
                            logging.getLogger(__name__).debug("project restore broadcast failed", exc_info=True)
            if ok and not method.endswith(".list"):
                event = (
                    method.replace(".archive", ".archived")
                    .replace(".unarchive", ".unarchived")
                    .replace(".delete", ".deleted")
                )
                # Match the caller's user boundary; never broadcast personal IDs
                # across all tenants connected to the Gateway.
                if method.startswith("project.sessions."):
                    event = "session.archived" if method.endswith(".archive") else "session.deleted"
                if method.startswith(("session.", "project.sessions.")):
                    items = completed if closing else payload.get("results", [payload])
                    for item in items:
                        if item.get("ok", True) and item.get("session_id"):
                            clear_expert = getattr(channel, "clear_expert_processing", None)
                            session_closed = (
                                event in {"session.archived", "session.deleted"}
                                and "operation_id" not in payload
                            )
                            if callable(clear_expert) and session_closed:
                                clear_expert(item["session_id"])
                            send_event = getattr(channel, "send_event", None)
                            if callable(send_event):
                                # Windows bound to the Session, and always the caller.
                                targets = session_event_clients(user_id, item["session_id"]) if session_event_clients else []
                                if not any(client_ws is ws for client_ws in targets):
                                    targets = [*targets, ws]
                                for client_ws in targets:
                                    if scope_key(user_id, client_ws) == scope_key(user_id, ws):
                                        await send_event(client_ws, event, item)
                elif "operation_id" not in payload and (method != "project.delete" or payload.get("deleted")):
                    send_event = getattr(channel, "send_event", None)
                    if callable(send_event):
                        await send_event(ws, event, payload)

        return handle

    for method in (
        "session.archive",
        "session.unarchive",
        "session.archived.list",
        "session.delete",
        "project.sessions.archive",
        "project.sessions.delete_archived",
    ):
        (register_method or channel.register_method)(method, handler(method))
