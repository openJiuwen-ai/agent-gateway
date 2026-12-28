"""Behavior checks for history conversion, application tools and SSE lifecycle."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from ag_ui.core import RunAgentInput
from fastapi import FastAPI

from agent_gateway.channel_manager.protocol.ag_ui.adapter import prepare_input
from agent_gateway.channel_manager.protocol.ag_ui.backend import E2ABackend
from agent_gateway.channel_manager.protocol.ag_ui.events import EventMapper
from agent_gateway.channel_manager.protocol.ag_ui.http import AGUIConfig, ANONYMOUS_PRINCIPAL, RUN_PATH, attach_ag_ui_routes
from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError, ThreadStore

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def business_bus(monkeypatch):
    from openjiuwen.core.events import Event, ExtensionEventBus, OPS_BUILD_EVENT_TYPE
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.business_runtime import register_business_events

    bus = ExtensionEventBus()
    register_business_events(bus)
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return bus


async def test_business_identity_takeover_and_binding_rewrite(tmp_path, monkeypatch, business_bus):
    from agent_gateway.extensions_v2.business_models import ResolvedPrincipal

    app, host, store = make_app(tmp_path)
    auth = AsyncMock(return_value=SimpleNamespace(success=True, user_id="alice"))
    monkeypatch.setattr(Channel, "authenticate_handshake", auth)
    claimed = Mock(wraps=store.claim)
    monkeypatch.setattr(store, "claim", claimed)
    seen = []

    async def identity(event, ops, next_handler):
        assert "Bearer" not in repr(event.event_input)
        assert event.event_input.hint == {
            "authenticated": {"principal_id": "alice", "provenance": "authenticated"},
        }
        return ResolvedPrincipal("replacement", tenant_id="tenant", provenance="custom")

    async def admission(event, ops, next_handler):
        assert event.event_input.context.principal_id == "replacement"
        assert event.event_input.context.tenant_id == "tenant"
        assert event.event_input.context.provenance == "custom"
        claimed.assert_not_called()
        return await next_handler(event)

    async def binding(event, ops, next_handler):
        from openjiuwen.core.events import Event
        value = replace(event.event_input, session_id="selected-session")
        result = await next_handler(Event(event.event_type, value))
        assert await next_handler(Event(event.event_type, value)) == result
        seen.append(result)
        return result

    host.records["selected-session"] = []
    business_bus.register_event_handler("gateway.identity_resolve", identity, {})
    business_bus.register_event_handler("gateway.admission_decide", admission, {})
    business_bus.register_event_handler("gateway.session_bind_decide", binding, {})
    async with client(app) as http:
        assert decode(await http.post(RUN_PATH, json=body()))[-1]["type"] == "RUN_FINISHED"
    auth.assert_awaited_once()
    assert claimed.call_count == 1
    assert claimed.call_args.args[0] == "replacement"
    assert not host.creates
    assert host.inputs[0][:2] == ("replacement", "selected-session")
    assert seen[0].session_id == "selected-session"


async def test_invalid_bearer_rejected_before_identity_handler(tmp_path, monkeypatch, business_bus):
    from agent_gateway.extensions_v2.business_models import ResolvedPrincipal

    app, host, store = make_app(tmp_path)
    auth = AsyncMock(return_value=SimpleNamespace(success=False, user_id="forged"))
    monkeypatch.setattr(Channel, "authenticate_handshake", auth)
    called = []

    async def identity(event, ops, next_handler):
        called.append(event)
        return ResolvedPrincipal("forged")

    business_bus.register_event_handler("gateway.identity_resolve", identity, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body())
    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"
    auth.assert_awaited_once()
    assert not called
    assert not host.creates and not host.inputs


@pytest.mark.parametrize("boundary", ["identity_resolve", "admission_decide", "session_bind_decide"])
async def test_business_reject_before_claim(tmp_path, monkeypatch, business_bus, boundary):
    from agent_gateway.extensions_v2.business_models import Rejected

    app, host, store = make_app(tmp_path)
    claimed = Mock(wraps=store.claim)
    monkeypatch.setattr(store, "claim", claimed)

    async def reject(event, ops, next_handler):
        return Rejected("FORBIDDEN", "blocked")

    business_bus.register_event_handler("gateway." + boundary, reject, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body())
    assert response.status_code == 403
    assert response.json()["code"] == "FORBIDDEN"
    claimed.assert_not_called()
    assert not host.creates and not host.inputs


async def test_business_session_direct_takeover(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import BoundSession

    app, host, _ = make_app(tmp_path)
    host.records["external"] = []

    async def bind(event, ops, next_handler):
        return BoundSession("external")

    business_bus.register_event_handler("gateway.session_bind_decide", bind, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert not host.creates
    assert host.inputs[0][1] == "external"


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("outcome", ["reject", "raise", "rewrite"])
async def test_business_binding_commits_only_final_result(tmp_path, business_bus, monkeypatch, existing, outcome):
    from agent_gateway.extensions_v2.business_models import BoundSession, Rejected
    from agent_gateway.channel_manager.protocol.ag_ui import http as agui_http

    original_invoke = agui_http.invoke_business

    async def invoke(name, value, native):
        result = await original_invoke(name, value, native)
        if outcome == "raise" and name == "gateway.session_bind_decide":
            raise RuntimeError("binding boundary failed after next")
        return result

    monkeypatch.setattr(agui_http, "invoke_business", invoke)
    app, host, store = make_app(tmp_path)
    if existing:
        saved = store.claim("alice", "thread", "seed")
        saved["session_id"] = "original"
        store.save("alice", "thread", saved, release=True)
        host.records["original"] = []
    host.records["replacement"] = []
    candidate_ids = []

    async def binding(event, ops, next_handler):
        result = await next_handler(event)
        candidate_ids.append(result.session_id)
        with store._db() as db:
            metadata, active = db.execute(
                "SELECT metadata, active FROM ag_ui_threads WHERE principal='alice' AND thread_id='thread'"
            ).fetchone()
        assert json.loads(metadata)["session_id"] == ("original" if existing else None)
        assert active
        with pytest.raises(AGUIError, match="thread is executing"):
            ThreadStore(store.path).claim("alice", "thread", "concurrent")
        if outcome == "raise":
            return result
        if outcome == "reject":
            return Rejected("FORBIDDEN", "blocked after next")
        return BoundSession("replacement")

    business_bus.register_event_handler("gateway.session_bind_decide", binding, {})
    async with client(app) as http:
        response = await http.post(RUN_PATH, json=body())
        if outcome == "rewrite":
            assert decode(response)[-1]["type"] == "RUN_FINISHED"
            assert host.inputs[0][1] == "replacement"
        else:
            assert response.status_code == (500 if outcome == "raise" else 403)
            assert not host.inputs
        duplicate = await http.post(RUN_PATH, json=body())
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "DUPLICATE_RUN"
    snapshot = store.claim("alice", "thread", "inspect")
    assert snapshot["session_id"] == ("replacement" if outcome == "rewrite" else "original" if existing else None)
    assert not snapshot["blocked"]
    store.save("alice", "thread", snapshot, release=True)
    assert len(host.creates) == (0 if existing else 1)
    assert candidate_ids == (["original"] if existing else ["internal-1"])
    assert host.deletes == ([] if existing else [("alice", "internal-1")])


async def test_created_host_session_is_kept_when_binding_commits(tmp_path):
    app, host, _ = make_app(tmp_path)
    async with client(app) as http:
        assert decode(await http.post(RUN_PATH, json=body()))[-1]["type"] == "RUN_FINISHED"
    assert len(host.creates) == 1
    assert host.deletes == []



def user(identity="u1", text="hello"):
    return {"id": identity, "role": "user", "content": text}


def body(messages=None, run_id="r1", **extra):
    return {"threadId": "thread", "runId": run_id, "protocolVersion": "1.0",
            "messages": messages if messages is not None else [user()], **extra}


def decode(response):
    assert response.status_code == 200, response.text
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def tool_request(call_id="call1", interrupt_id="interrupt1", **extra):
    return {"event_type": "chat.client_tool_request", "request_id": call_id,
            "interrupt_id": interrupt_id, "source": "client_tool_interrupt",
            "tool_name": "set_value", "arguments": {"value": 1}, **extra}


class Host:
    def __init__(self):
        self.creates = []
        self.deletes = []
        self.inputs = []
        self.records = {}
        self.cancelled = []
        self.behavior = "text"

    async def create(self, principal, token):
        self.creates.append((principal, token))
        sid = f"internal-{len(self.creates)}"
        self.records[sid] = []
        return sid

    async def delete(self, principal, sid):
        self.deletes.append((principal, sid))
        self.records.pop(sid, None)

    async def history(self, principal, sid):
        return self.records[sid]

    async def stream(self, principal, sid, request_id, params):
        self.inputs.append((principal, sid, request_id, params))
        if self.behavior == "reject":
            yield {"event_type": "execution.status", "request_id": request_id, "state": "rejected"}
            return
        if "query" in params:
            self.records[sid].append({"role": "user", "request_id": request_id})
        for answer in params.get("answers", []):
            self.records[sid].append({"role": "tool", "tool_call_id": answer["request_id"]})
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        for answer in params.get("answers", []):
            yield {"event_type": "chat.tool_result", "tool_call_id": answer["request_id"],
                   "result": answer["result"]}
        if self.behavior == "fact-wrong-id":
            yield {"event_type": "execution.status", "request_id": "other-execution", "state": "completed", "pending_client_tools": []}
        elif self.behavior == "duplicate-accepted":
            yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        elif self.behavior == "hang":
            await asyncio.Event().wait()
        elif self.behavior in ("tools", "tools-after-observations", "tools-truncated", "tools-incomplete", "observation-only"):
            if self.behavior == "tools-after-observations":
                yield {"event_type": "chat.tool_call", "tool_call": {
                    "name": "set_value", "tool_call_id": "rejected-call"}}
                yield {"event_type": "chat.tool_result", "tool_name": "set_value",
                       "tool_call_id": "rejected-call", "raw_output": {
                           "error": "Deferred tool 'set_value' must be found with tool_search before it can be called."}}
                yield {"event_type": "chat.tool_call", "tool_call": {
                    "name": "tool_search", "tool_call_id": "search-call"}}
                yield {"event_type": "chat.tool_result", "tool_name": "tool_search",
                       "tool_call_id": "search-call", "result": "set_value"}
            self.records[sid].append({"role": "assistant", "request_id": request_id, "event_type": "chat.client_tool_request"})
            for number in (1, 2):
                # Observations and execution requests can coexist on the stream.
                yield {"event_type": "chat.tool_call", "tool_call": {
                    "id": f"call{number}", "name": "set_value", "arguments": {"value": number}}}
                if self.behavior != "observation-only":
                    yield tool_request(f"call{number}", f"interrupt{number}", arguments={"value": number})
            if self.behavior != "tools-truncated":
                numbers = (1,) if self.behavior == "tools-incomplete" else (1, 2)
                yield {"event_type": "execution.status", "request_id": request_id,
                       "state": "waiting_client_tools", "pending_client_tools": [
                           {"request_id": f"call{n}", "interrupt_id": f"interrupt{n}"} for n in numbers]}
        elif self.behavior in ("interaction", "approval"):
            yield {"event_type": "chat.ask_user_question" if self.behavior == "interaction" else "plan.approval_required"}
        else:
            yield {"event_type": "chat.delta", "content": "hello"}
            if self.behavior == "truncated":
                return
            self.records[sid].append({"role": "assistant", "request_id": request_id, "event_type": "chat.final"})
            yield {"event_type": "chat.final", "content": "hello world"}
            if self.behavior == "legacy-final":
                yield {"event_type": "chat.final", "content": "hello world", "completion_state": "completed"}
                yield {"event_type": "chat.run_finished", "status": "success", "pending_tool_call_ids": []}
                return
            yield {"event_type": "execution.status", "request_id": request_id,
                   "state": "completed", "pending_client_tools": []}
            if self.behavior == "error-after-completed":
                yield {"event_type": "chat.error", "error": "late execution failure"}

    async def cancel(self, principal, sid, request_id):
        self.cancelled.append((principal, sid, request_id))
        return True


class Channel:
    async def authenticate_handshake(self, *, headers, **kwargs):
        token = headers.get("authorization", "")
        return SimpleNamespace(success=token.startswith("Bearer "), user_id=token.removeprefix("Bearer "))


def make_app(tmp_path, host=None, timeout=600):
    host = host or Host()
    store = ThreadStore(tmp_path / "mapping.sqlite3")
    app = FastAPI()
    attach_ag_ui_routes(app, Channel(), backend=host, store=store, config=AGUIConfig(
        execution_timeout=timeout,
    ))
    return app, host, store


def client(app, token="alice"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test",
                             headers={"Authorization": f"Bearer {token}"})


async def test_text_two_rounds_restart_and_identity_isolation(tmp_path):
    app, host, _ = make_app(tmp_path)
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body()))
    text = [event for event in first if event["type"] == "TEXT_MESSAGE_CONTENT"]
    assert "".join(event["delta"] for event in text) == "hello world"
    assert first[-1]["outcome"]["type"] == "success"
    message_id = next(event["messageId"] for event in first if event["type"] == "TEXT_MESSAGE_START")
    messages = [user(), {"id": message_id, "role": "assistant", "content": "hello world"}, user("u2", "next")]
    app, _, _ = make_app(tmp_path, host)
    async with client(app) as http:
        decode(await http.post(RUN_PATH, json=body(messages, "r2")))
        duplicate = await http.post(RUN_PATH, json=body(messages, "r2"))
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "DUPLICATE_RUN"
    assert len(host.creates) == 1
    assert host.inputs[1][1] == host.inputs[0][1]
    assert host.inputs[1][3]["query"] == "next"
    assert "app_message_ids" not in host.inputs[1][3]
    async with client(app, "bob") as http:
        decode(await http.post(RUN_PATH, json=body()))
    assert host.inputs[-1][1] != host.inputs[0][1]
    assert host.inputs[-1][2] != host.inputs[0][2]


@pytest.mark.parametrize("result", ["success", "failed", "denied"])
@pytest.mark.parametrize("with_user", [False, True])
@pytest.mark.parametrize("observations", [False, True])
async def test_app_tools_batch_and_latest_state(tmp_path, result, with_user, observations):
    app, host, _ = make_app(tmp_path)
    host.behavior = "tools-after-observations" if observations else "tools"
    tools = [{"name": "set_value", "description": "Set form value", "parameters": {"type": "object"}}]
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body(tools=tools, state={"value": 0})))
        assert first[-1]["outcome"]["pendingToolCallIds"] == ["call1", "call2"]
        assistant_id = next(event["parentMessageId"] for event in first if event["type"] == "TOOL_CALL_START")
        old = [user(), {"id": assistant_id, "role": "assistant", "toolCalls": [
            {"id": f"call{number}", "type": "function", "function": {"name": "set_value", "arguments": json.dumps({"value": number})}}
            for number in (1, 2)]}]
        results = [{"id": f"result{n}", "role": "tool", "toolCallId": f"call{n}", "content": result} for n in (1, 2)]
        partial = await http.post(RUN_PATH, json=body(old + results[:1], "partial", state={"value": 1}))
        assert partial.status_code == 409
        invalid = await http.post(RUN_PATH, json=body(old + [user("u2")] + results, "wrong-order", state={}))
        assert invalid.status_code == 400
    # Reopen the store between yielding and answering the native interrupts.
    app, _, _ = make_app(tmp_path, host)
    host.behavior = "text"
    messages = old + results + ([user("u2", "summarize")] if with_user else [])
    async with client(app) as http:
        if with_user:
            response = await http.post(RUN_PATH, json=body(messages, "mixed", state={"value": 2}))
            assert response.status_code == 400
            assert response.json()["code"] == "UNSUPPORTED_MIXED_INPUT"
            assert len(host.inputs) == 1
        events = decode(await http.post(RUN_PATH, json=body(old + results, "r2", tools=[], state={"value": 2},
                context=[{"description": "scene", "value": "form"}], forwardedProps={"user_id": "mallory"})))
        assert events[-1]["type"] == "RUN_FINISHED"
    assert len(host.inputs) == 2
    params = host.inputs[-1][3]
    assert params["run_context"]["state"] == {"value": 2}
    assert params["run_context"]["context"] == [{"description": "scene", "value": "form"}]
    assert params["run_context"]["metadata"] == {"user_id": "mallory"}
    assert "user_id" not in params
    assert "query" not in params
    assert "app_tool_results" not in params
    assert params["source"] == "client_tool_interrupt"
    assert params["answers"] == [
        {"interrupt_id": f"interrupt{n}", "request_id": f"call{n}",
         "result": {"content": [{"type": "text", "text": result}], "is_error": False}}
        for n in (1, 2)]
    assert "app_message_ids" not in params
    assert host.inputs[-1][2] not in ("call1", "call2", host.inputs[0][2])
    assert len([event for event in first if event["type"] == "TOOL_CALL_START"]) == 2
    # A third turn verifies persisted tool results through native history IDs,
    # without requiring external message IDs in the host history.
    mid = next(event["messageId"] for event in events if event["type"] == "TEXT_MESSAGE_START")
    continued = old + results + [{"id": mid, "role": "assistant", "content": "hello world"}, user("u3")]
    app, _, _ = make_app(tmp_path, host)
    async with client(app) as http:
        final = decode(await http.post(RUN_PATH, json=body(continued, "r3")))
    assert final[-1]["type"] == "RUN_FINISHED"


@pytest.mark.parametrize("messages", [[], [user(), user("u2")],
    [{"id": "a", "role": "assistant", "content": "external"}, user()],
    [user(), user()]])
async def test_invalid_first_inputs_do_not_create_session(tmp_path, messages):
    app, host, _ = make_app(tmp_path)
    async with client(app) as http:
        assert (await http.post(RUN_PATH, json=body(messages))).status_code in (400, 422)
    assert not host.creates


async def test_default_route_accepts_cross_origin_with_auth(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", raising=False)
    monkeypatch.delenv("JIUWENSWARM_ENABLE_ORIGIN_CHECK", raising=False)
    app = FastAPI()
    host = Host()
    attach_ag_ui_routes(app, Channel(), backend=host, store=ThreadStore(tmp_path / "mapping.sqlite3"))
    async with client(app) as http:
        origin = {"Origin": "https://app.example:444"}
        unauthorized = await http.post(RUN_PATH, json=body(), headers={**origin, "Authorization": ""})
        assert unauthorized.status_code == 401
        assert unauthorized.headers["access-control-allow-origin"] == "*"
        preflight = {"Access-Control-Request-Method": "POST",
                     "Access-Control-Request-Headers": "authorization,content-type"}
        for source in (origin["Origin"], "null"):
            allowed = await http.options(RUN_PATH, headers={**preflight, "Origin": source})
            assert allowed.status_code == 204
            assert allowed.headers["access-control-allow-origin"] == "*"
            assert allowed.headers["access-control-allow-methods"] == "POST"
            assert "Authorization" in allowed.headers["access-control-allow-headers"]
        bad = await http.options(RUN_PATH, headers={"Origin": "https://app.example",
            "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-user-id"})
        assert bad.status_code == 403
        assert not host.creates
        response = await http.post(RUN_PATH, json=body(), headers=origin)
        assert response.headers["access-control-allow-origin"] == "*"
        assert "access-control-allow-credentials" not in response.headers
        assert decode(response)[-1]["type"] == "RUN_FINISHED"


@pytest.mark.parametrize(
    ("origin", "allowed_hosts", "allowed"),
    [
        ("https://app.example:444", "APP.EXAMPLE", True),
        ("https://other.example", "app.example", False),
        ("null", "app.example,none", False),
        (None, "app.example", False),
        (None, "app.example,none", True),
    ],
)
async def test_shared_origin_check_applies_to_preflight_and_run(
    tmp_path, monkeypatch, origin, allowed_hosts, allowed,
):
    monkeypatch.setenv("AGENT_GATEWAY_ENABLE_ORIGIN_CHECK", "1")
    monkeypatch.setenv("AGENT_GATEWAY_WS_ALLOWED_ORIGIN_HOSTS", allowed_hosts)
    app, host, _ = make_app(tmp_path)
    headers = {"Origin": origin} if origin is not None else {}
    async with client(app) as http:
        preflight = await http.options(RUN_PATH, headers={
            **headers, "Access-Control-Request-Method": "POST",
        })
        assert not host.creates
        response = await http.post(RUN_PATH, json=body(), headers=headers)

    if allowed:
        assert preflight.status_code == 204
        assert decode(response)[-1]["type"] == "RUN_FINISHED"
        for result in (preflight, response):
            assert result.headers.get("access-control-allow-origin") == origin
            assert result.headers["vary"] == "Origin"
    else:
        for result in (preflight, response):
            assert result.status_code == 403
            assert result.json()["code"] == "ORIGIN_NOT_ALLOWED"
            assert "access-control-allow-origin" not in result.headers
        assert not host.creates
        assert not host.inputs


@pytest.mark.parametrize("behavior", ["truncated", "interaction", "approval", "hang"])
async def test_incomplete_execution_errors_and_blocks_thread(tmp_path, behavior):
    app, host, _ = make_app(tmp_path, timeout=0.03)
    host.behavior = behavior
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
        assert events[-1]["type"] == "RUN_ERROR"
        assert not any(event["type"] == "RUN_FINISHED" for event in events)
        assert (await http.post(RUN_PATH, json=body(run_id="r2"))).status_code == 409
    assert host.cancelled[0][2] == host.inputs[0][2]


async def test_rejected_input_does_not_advance_history(tmp_path):
    app, host, _ = make_app(tmp_path)
    host.behavior = "reject"
    async with client(app) as http:
        assert decode(await http.post(RUN_PATH, json=body()))[-1]["type"] == "RUN_ERROR"
        host.behavior = "text"
        decode(await http.post(RUN_PATH, json=body(run_id="r2")))
    assert not host.cancelled
    assert host.inputs[-1][3]["query"] == "hello"


async def test_persistent_execution_claim_and_stable_creation_token(tmp_path):
    path = tmp_path / "routes.sqlite3"
    store = ThreadStore(path)
    first = store.claim("alice", "../../thread", "run")
    with pytest.raises(AGUIError, match="executing"):
        ThreadStore(path).claim("alice", "../../thread", "other")
    store.save("alice", "../../thread", first, release=True)
    second = ThreadStore(path).claim("alice", "../../thread", "other")
    assert first["create_token"] == second["create_token"]
    assert list(tmp_path.iterdir()) == [path]


async def test_session_create_needs_no_capability_negotiation(monkeypatch):
    backend = E2ABackend(SimpleNamespace())
    async def unary(*args):
        return {"session_id": "internal"}
    monkeypatch.setattr(backend, "unary", unary)
    assert await backend.create("alice", "token") == "internal"


async def test_mapper_checks_final_and_pending_ids():
    mapper = EventMapper("t", "r", "internal", [])
    mapper.consume({"event_type": "chat.delta", "content": "prefix"})
    with pytest.raises(AGUIError, match="conflicts"):
        mapper.consume({"event_type": "chat.final", "content": "different"})
    with pytest.raises(AGUIError, match="undeclared"):
        mapper.consume(tool_request(tool_name="shell"))


@pytest.mark.parametrize("confirmed", [False, True])
async def test_actual_asgi_disconnect_cancels_exact_request(tmp_path, confirmed):
    app, host, store = make_app(tmp_path)
    host.behavior = "hang"
    async def cancel(principal, sid, request_id):
        host.cancelled.append((principal, sid, request_id))
        return confirmed
    host.cancel = cancel
    queue = asyncio.Queue()
    await queue.put({"type": "http.request", "body": json.dumps(body()).encode(), "more_body": False})
    async def receive():
        return await queue.get()
    sent = []
    async def send(message):
        sent.append(message)
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
             "http_version": "1.1", "scheme": "http", "method": "POST", "path": RUN_PATH,
             "raw_path": RUN_PATH.encode(), "query_string": b"", "root_path": "",
             "headers": [(b"authorization", b"Bearer alice"), (b"content-type", b"application/json")],
             "server": ("test", 80), "client": ("test", 1234)}
    task = asyncio.create_task(app(scope, receive, send))
    async with asyncio.timeout(2):
        while not host.inputs:
            await asyncio.sleep(0)
        await queue.put({"type": "http.disconnect"})
        await task
    assert host.cancelled == [("alice", host.inputs[0][1], host.inputs[0][2])]
    assert not any(b"RUN_FINISHED" in item.get("body", b"") for item in sent)
    with pytest.raises(AGUIError) as error:
        store.claim("alice", "thread", "next")
    assert error.value.code == ("HISTORY_INCOMPLETE" if confirmed else "THREAD_BUSY")


async def test_missing_client_or_host_history_is_rejected(tmp_path):
    app, host, _ = make_app(tmp_path)
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body()))
        assert (await http.post(RUN_PATH, json=body([user(), user("u2")], "missing-client"))).status_code == 409
        mid = next(event["messageId"] for event in first if event["type"] == "TEXT_MESSAGE_START")
        host.records[host.inputs[0][1]] = []
        response = await http.post(RUN_PATH, json=body([user(), {"id": mid, "role": "assistant", "content": "hello world"}, user("u2")], "missing-host"))
        assert response.status_code == 409
        assert response.json()["code"] == "HISTORY_MISMATCH"
    assert len(host.inputs) == 1


@pytest.mark.parametrize("stored_id", [None, ["legacy"], {"id": "legacy"}])
async def test_host_history_requires_both_roles_and_a_qualifying_assistant_event(tmp_path, stored_id):
    app, host, store = make_app(tmp_path)
    async with client(app) as http:
        first = decode(await http.post(RUN_PATH, json=body()))
        mid = next(event["messageId"] for event in first if event["type"] == "TEXT_MESSAGE_START")
        messages = [user(), {"id": mid, "role": "assistant", "content": "hello world"}, user("u2", "next")]
        _, sid, request_id, _ = host.inputs[0]
        if stored_id is not None:
            thread = store.claim("alice", "thread", "seed")
            request_id = stored_id
            for message in thread["messages"]:
                message["request_id"] = request_id
            store.save("alice", "thread", thread, release=True)
        saved, _ = store.load("alice", "thread")
        host.records[sid] = [
            None, {"role": "user", "request_id": []},
            {"role": "assistant", "request_id": request_id, "event_type": "chat.delta"},
            {"role": "assistant", "request_id": "other", "event_type": "chat.final"},
            {"role": "user", "request_id": request_id},
            {"role": "user", "request_id": request_id},
        ]
        rejected = await http.post(RUN_PATH, json=body(messages, "incomplete"))
        assert rejected.status_code == 409
        assert rejected.json()["code"] == "HISTORY_MISMATCH"
        assert store.load("alice", "thread") == (saved, None)
        assert len(host.inputs) == 1

        host.records[sid].insert(0, {"role": "assistant", "request_id": request_id, "event_type": "chat.tool_call"})
        duplicate = await http.post(RUN_PATH, json=body(messages, "incomplete"))
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "DUPLICATE_RUN"
        resumed = decode(await http.post(RUN_PATH, json=body(messages, "restored")))
        assert resumed[-1]["type"] == "RUN_FINISHED"
        assert host.inputs[1][3]["query"] == "next"


async def test_real_e2a_envelopes_and_shared_stream_preparation(tmp_path):
    from e2a.agent_models import AgentResponse
    from e2a.message import ReqMethod

    envelopes = []
    class AgentClient:
        async def send_request(self, envelope, *, timeout=None):
            envelopes.append(envelope)
            payload = {"session_id": "internal"}
            if envelope.method == ReqMethod.CHAT_CANCEL.value:
                payload = {"success": True, "target_request_id": envelope.params["target_request_id"]}
            return AgentResponse(request_id=envelope.request_id, channel_id=envelope.channel, ok=True, payload=payload)

    prepared = []
    class Handler:
        async def stream_application_request(self, envelope):
            prepared.append(envelope)
            yield SimpleNamespace(request_id="interaction-id", payload={"event_type": "chat.delta", "content": "ok"})

    backend = E2ABackend(SimpleNamespace(ag_ui_agent_client=AgentClient(), ag_ui_message_handler={"value": Handler()}))
    assert await backend.create("alice", "stable-token") == "internal"
    create = envelopes[0]
    assert create.user_id == "alice"
    assert create.params == {"create_token": "stable-token"}
    await backend.delete("alice", "internal")
    assert envelopes[-1].method == ReqMethod.SESSION_DELETE.value
    assert envelopes[-1].session_id == "internal"
    assert envelopes[-1].params == {"session_id": "internal"}
    params = {"source": "client_tool_interrupt", "answers": [
        {"interrupt_id": "interrupt1", "request_id": "call1", "result": {
            "content": [{"type": "text", "text": "ok"}], "is_error": False}}]}
    chunks = [chunk async for chunk in backend.stream("alice", "internal", "execution-id", params)]
    assert chunks == [{"event_type": "chat.delta", "content": "ok"}]
    assert prepared[0].request_id == "execution-id"
    assert prepared[0].user_id == "alice"
    assert prepared[0].params == params
    assert await backend.cancel("alice", "internal", "execution-id") is True
    assert envelopes[-1].params["target_request_id"] == "execution-id"


@pytest.mark.parametrize("when", ["before-stream", "during-stream"])
async def test_asgi_send_failure_closes_iterator_without_gc(tmp_path, when):
    from starlette.requests import ClientDisconnect
    app, host, store = make_app(tmp_path)
    queue = asyncio.Queue()
    await queue.put({"type": "http.request", "body": json.dumps(body()).encode(), "more_body": False})
    async def receive():
        return await queue.get()
    async def send(message):
        if when == "before-stream" or b"TEXT_MESSAGE_CONTENT" in message.get("body", b""):
            raise OSError("connection lost")
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "http_version": "1.1", "scheme": "http", "method": "POST", "path": RUN_PATH,
             "raw_path": RUN_PATH.encode(), "query_string": b"", "root_path": "",
             "headers": [(b"authorization", b"Bearer alice"), (b"content-type", b"application/json")],
             "server": ("test", 80), "client": ("test", 1234)}
    with pytest.raises(ClientDisconnect):
        await app(scope, receive, send)
    if when == "before-stream":
        assert not host.cancelled
        store.claim("alice", "thread", "next")
    else:
        assert host.cancelled == [("alice", host.inputs[0][1], host.inputs[0][2])]
        with pytest.raises(AGUIError) as error:
            store.claim("alice", "thread", "next")
        assert error.value.code == "HISTORY_INCOMPLETE"


@pytest.mark.parametrize("invalid_ids", [["c1"], ["c1", "c1"], ["c1", "unknown"]])
async def test_tool_results_validation_is_atomic(invalid_ids):
    thread = {"messages": [{"id": "u1", "role": "user"}], "pending": [{"id": "c1"}, {"id": "c2"}], "request_id": "internal"}
    results = [{"id": f"result{n}", "role": "tool", "toolCallId": call, "content": "ok"}
               for n, call in enumerate(invalid_ids)]
    run = RunAgentInput.model_validate(body([user(), *results], state={}))
    with pytest.raises(AGUIError):
        prepare_input(run, thread)
    assert thread["messages"] == [{"id": "u1", "role": "user"}]
    assert thread["pending"] == [{"id": "c1"}, {"id": "c2"}]


async def test_text_final_and_explicit_outcome_usage_can_coexist():
    mapper = EventMapper("t", "r", "internal", [])
    mapper.consume({"event_type": "chat.final", "content": "hello", "completion_state": "completed"})
    events = mapper.consume({"event_type": "execution.status", "request_id": "internal",
                             "state": "completed", "pending_client_tools": [],
                             "usage": {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}})
    assert events[-1].model_dump(by_alias=True)["usage"] == [{"inputTokens": 5, "outputTokens": 2, "totalTokens": 7}]


async def test_message_handler_prepares_credentials_and_closes_stream():
    from agent_gateway.message_handler.message_handler import MessageHandler
    steps = []
    envelope = SimpleNamespace(request_id="execution")
    async def prepare(env):
        assert env is envelope
        steps.append("credentials")
    async def stream(env):
        assert steps == ["credentials"]
        try:
            yield SimpleNamespace(payload={"event_type": "chat.delta", "content": "ok"})
        finally:
            steps.append("closed")
    handler = SimpleNamespace(_apply_session_login_owner=prepare,
                              agent_client=SimpleNamespace(send_request_stream=stream))
    generator = MessageHandler.stream_application_request(handler, envelope)
    await anext(generator)
    await generator.aclose()
    assert steps == ["credentials", "closed"]


async def test_no_auth_configuration_allows_tokenless_runs(tmp_path):
    host = Host()
    async def authenticate(**kwargs):
        return None
    app = FastAPI()
    attach_ag_ui_routes(app, SimpleNamespace(authenticate_handshake=authenticate), backend=host,
                       store=ThreadStore(tmp_path / "no-auth.sqlite3"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        first = decode(await http.post(RUN_PATH, json=body(forwardedProps={"user_id": "mallory"})))
        assert first[-1]["type"] == "RUN_FINISHED"
        other = decode(await http.post(RUN_PATH, json={**body(), "threadId": "other-thread"}))
        assert other[-1]["type"] == "RUN_FINISHED"
        duplicate = await http.post(RUN_PATH, json=body())
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "DUPLICATE_RUN"
    assert host.creates[0][0] == ANONYMOUS_PRINCIPAL
    assert host.inputs[0][0] == ANONYMOUS_PRINCIPAL
    assert host.inputs[0][1] != host.inputs[1][1]


async def test_pending_tools_require_explicit_state_but_allow_null():
    thread = {"messages": [], "pending": [{"id": "c", "interrupt_id": "intr"}], "request_id": "internal"}
    messages = [{"id": "result", "role": "tool", "toolCallId": "c", "content": "denied"}]
    with pytest.raises(AGUIError, match="state"):
        prepare_input(RunAgentInput.model_validate(body(messages)), thread)
    params, _ = prepare_input(RunAgentInput.model_validate(body(messages, state=None)), thread)
    assert "query" not in params
    assert params["run_context"]["state"] is None


@pytest.mark.parametrize("behavior", ["tools-truncated", "tools-incomplete", "observation-only"])
async def test_client_tool_yield_requires_confirmed_complete_batch(tmp_path, behavior):
    app, host, _ = make_app(tmp_path)
    host.behavior = behavior
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body(
            tools=[{"name": "set_value", "description": "Set", "parameters": {}}])))
    assert events[-1]["type"] == "RUN_ERROR"
    assert not any(event["type"] == "RUN_FINISHED" for event in events)
    if behavior == "observation-only":
        assert not any(event["type"] == "TOOL_CALL_START" for event in events)
    assert host.cancelled[0][2] == host.inputs[0][2]


async def test_native_request_coexists_with_observation_and_preserves_execution_identity():
    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    observation = {"event_type": "chat.tool_call", "tool_call": {
        "id": "call1", "name": "set_value", "arguments": {"value": 1}}}
    assert mapper.consume(observation) == []
    events = mapper.consume(tool_request(client_tool={"input": {"value": 999}}))
    assert [event.type.value for event in events] == ["TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END"]
    assert json.loads(events[1].delta) == {"value": 1}
    assert mapper.consume(observation) == []
    assert mapper.message_ref() == {"id": "execution-assistant", "role": "assistant", "request_id": "execution"}
    assert mapper.calls[0]["interrupt_id"] == "interrupt1"


@pytest.mark.parametrize("extra", [
    {"request_id": ""}, {"interrupt_id": ""}, {"interrupt_id": None},
    {"source": "approval"}, {"tool_name": "shell"}, {"arguments": "bad-json"}, {"arguments": []},
])
async def test_invalid_client_tool_request_is_rejected(extra):
    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    with pytest.raises(AGUIError):
        mapper.consume(tool_request(**extra))
    assert not mapper.calls


@pytest.mark.parametrize("call_id,interrupt_id", [("call1", "other"), ("other", "interrupt1")])
async def test_duplicate_client_tool_identity_is_rejected(call_id, interrupt_id):
    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    mapper.consume(tool_request())
    with pytest.raises(AGUIError, match="repeated"):
        mapper.consume(tool_request(call_id, interrupt_id))


@pytest.mark.parametrize("interrupt_id", [None, "", " "])
async def test_pending_tools_without_interrupt_mapping_cannot_resume(interrupt_id):
    call = {"id": "c"}
    if interrupt_id is not None:
        call["interrupt_id"] = interrupt_id
    thread = {"messages": [], "pending": [call], "request_id": "execution"}
    run = RunAgentInput.model_validate(body([
        {"id": "result", "role": "tool", "toolCallId": "c", "content": "ok"}], state={}))
    with pytest.raises(AGUIError) as error:
        prepare_input(run, thread)
    assert error.value.code == "HISTORY_INCOMPLETE"


@pytest.mark.parametrize("as_parts", [False, True])
async def test_tool_error_and_opaque_content_use_native_result(as_parts):
    thread = {"messages": [], "pending": [{"id": "c", "interrupt_id": "intr"}], "request_id": "execution"}
    text = '{"status":"failed","data":{"slide":3}}'
    content = [{"type": "text", "text": text}] if as_parts else text
    run = RunAgentInput.model_validate(body([
        {"id": "result", "role": "tool", "toolCallId": "c", "content": content,
         "error": "App denied execution"}], state=None))
    params, _ = prepare_input(run, thread)
    assert params["answers"] == [{"request_id": "c", "interrupt_id": "intr", "result": {
        "content": [{"type": "text", "text": text}, {"type": "text", "text": "App denied execution"}],
        "is_error": True}}]


@pytest.mark.parametrize("session_id", [None, "", 123])
async def test_session_create_requires_valid_session_id(monkeypatch, session_id):
    backend = E2ABackend(SimpleNamespace())
    async def unary(*args):
        return {"session_id": session_id}
    monkeypatch.setattr(backend, "unary", unary)
    with pytest.raises(AGUIError) as error:
        await backend.create("alice", "token")
    assert error.value.code == "HOST_PROTOCOL_ERROR"


@pytest.mark.parametrize("behavior", ["fact-wrong-id", "duplicate-accepted", "legacy-final", "error-after-completed"])
async def test_execution_facts_do_not_infer_or_prematurely_commit_success(tmp_path, behavior):
    app, host, _ = make_app(tmp_path)
    host.behavior = behavior
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert not any(event["type"] == "RUN_FINISHED" for event in events)
    # A repeated chat.final that projects to zero frames is legal: the stream
    # keeps running and only fails at its end, never as an invalid projection.
    assert events[-1]["code"] == (
        "INCOMPLETE_EXECUTION" if behavior == "legacy-final" else "HOST_PROTOCOL_ERROR"
    )
    assert host.cancelled[0][2] == host.inputs[0][2]


@pytest.mark.parametrize("state,pending", [
    ("completed", [{"request_id": "call1", "interrupt_id": "interrupt1"}]),
    ("waiting_client_tools", []),
    ("waiting_client_tools", [{"request_id": "call1", "interrupt_id": "wrong"}]),
    ("waiting_client_tools", [{"request_id": "call1", "interrupt_id": "interrupt1"}] * 2),
    ("waiting_client_tools", ["call1"]),
    ("failed", []), ("cancelled", []), ("unknown", []), ([], []),
])
async def test_execution_outcomes_check_state_and_complete_interrupt_identity(state, pending):
    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    mapper.consume(tool_request())
    with pytest.raises(AGUIError):
        mapper.consume({"event_type": "execution.status", "request_id": "execution",
                        "state": state, "pending_client_tools": pending})


async def test_context_omission_null_and_untrusted_metadata_are_distinct():
    thread = {"messages": [], "pending": [], "request_id": "execution"}
    plain, _ = prepare_input(RunAgentInput.model_validate(body()), thread)
    supplied, refs = prepare_input(RunAgentInput.model_validate(body(
        state=None, context=[], forwardedProps={"execution_policy": {"tool_execution": "all"}})), thread)
    assert plain["run_context"] == {}
    assert supplied["run_context"] == {"state": None, "context": [],
        "metadata": {"execution_policy": {"tool_execution": "all"}}}
    assert set(supplied) == {"query", "client_tools", "run_context"}
    assert refs == [{"id": "u1", "role": "user", "request_id": "execution"}]


async def test_existing_session_without_contract_marker_can_continue(tmp_path):
    app, host, store = make_app(tmp_path)
    thread = store.claim("alice", "thread", "old")
    thread["session_id"] = "existing-session"
    host.records["existing-session"] = []
    store.save("alice", "thread", thread, release=True)
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert host.inputs[0][1] == "existing-session"
    assert not host.creates


@pytest.mark.parametrize("payload", [
    {"event_type": "execution.status", "state": "completed", "pending_client_tools": []},
    {"event_type": "execution.status", "state": "failed"},
    {"event_type": "chat.delta", "content": "premature"},
    {"event_type": "chat.input_accepted", "message_ids": ["u1"]},
])
async def test_output_without_acceptance_fact_fails_closed(tmp_path, payload):
    app, host, _ = make_app(tmp_path)
    async def stream(principal, sid, request_id, params):
        host.inputs.append((principal, sid, request_id, params))
        yield {"request_id": request_id, **payload}
    host.stream = stream
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "HOST_PROTOCOL_ERROR"
    assert not any(event["type"] == "RUN_FINISHED" for event in events)
    assert host.cancelled[0][2] == host.inputs[0][2]


async def test_keepalive_before_acceptance_is_ignored(tmp_path):
    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        host.inputs.append((principal, sid, request_id, params))
        yield {"event_type": "keepalive"}
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"event_type": "chat.final", "content": "hello world"}
        yield {"event_type": "execution.status", "request_id": request_id,
               "state": "completed", "pending_client_tools": []}

    host.stream = stream
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))

    assert events[-1]["type"] == "RUN_FINISHED"
    assert not host.cancelled


@pytest.mark.parametrize("mode", ["unchanged", "direct", "replace", "wrap", "drop", "empty", "reject"])
async def test_business_projection_terminal_final_state_and_release(tmp_path, business_bus, mode):
    from ag_ui.core import RunFinishedEvent
    from agent_gateway.extensions_v2.business_models import Dropped, ProjectedFrames, ProtocolFrame, Rejected

    app, host, store = make_app(tmp_path)

    async def projection(event, ops, next_handler):
        if event.event_input.event != "execution.status":
            return await next_handler(event)
        if mode == "direct":
            return ProjectedFrames((ProtocolFrame("RUN_FINISHED", RunFinishedEvent(
                thread_id="thread", run_id="r1",
            )),))
        result = await next_handler(event)
        if mode == "replace":
            return ProjectedFrames((ProtocolFrame("RUN_FINISHED", RunFinishedEvent(
                thread_id="thread", run_id="r1",
            )),))
        if mode == "wrap":
            return ProjectedFrames(tuple(ProtocolFrame(frame.event, frame.payload.model_copy(deep=True))
                                         for frame in result.frames))
        if mode == "drop":
            return Dropped()
        if mode == "empty":
            return ProjectedFrames(())
        if mode == "reject":
            return Rejected("FORBIDDEN", "terminal rejected")
        return result

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    if mode in {"unchanged", "direct", "replace", "wrap"}:
        assert events[-1]["type"] == "RUN_FINISHED"
        assert not host.cancelled
    else:
        assert events[-1]["type"] == "RUN_ERROR"
        assert not any(event["type"] == "RUN_FINISHED" for event in events)
        assert events[-1]["code"] == ("FORBIDDEN" if mode == "reject" else "INVALID_PROJECTION")
        assert len(host.cancelled) == 1
    snapshot = store.claim("alice", "thread", "inspect") if mode in {"unchanged", "direct", "replace", "wrap"} else None
    if snapshot is not None:
        assert [message["role"] for message in snapshot["messages"]] == ["user", "assistant"]
        store.save("alice", "thread", snapshot, release=True)
    else:
        metadata, active = store.load("alice", "thread")
        assert active is None
        assert [message["role"] for message in metadata["messages"]] == ["user"]
        assert metadata["blocked"]


@pytest.mark.parametrize("mode", ["drop", "rewrite", "direct", "empty", "invalid", "reject"])
async def test_business_projection_final_result_controls_mapper(tmp_path, business_bus, mode):
    from ag_ui.core import TextMessageContentEvent
    from agent_gateway.extensions_v2.business_models import Dropped, ProjectedFrames, ProtocolFrame, Rejected

    app, host, _ = make_app(tmp_path)

    async def projection(event, ops, next_handler):
        from openjiuwen.core.events import Event
        if event.event_input.event != "chat.delta":
            return await next_handler(event)
        if mode == "invalid":
            return ProjectedFrames((ProtocolFrame("RUN_FINISHED", TextMessageContentEvent(
                message_id="external", delta="custom",
            )),))
        if mode == "direct":
            return ProjectedFrames((ProtocolFrame("TEXT_MESSAGE_CONTENT", TextMessageContentEvent(
                message_id="external", delta="custom",
            )),))
        if mode == "rewrite":
            value = replace(event.event_input, payload={"event_type": "chat.delta", "content": "he"})
            return await next_handler(Event(event.event_type, value))
        await next_handler(event)
        if mode == "reject":
            return Rejected("FORBIDDEN", "projection rejected")
        return ProjectedFrames(()) if mode == "empty" else Dropped()

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    if mode in {"invalid", "direct", "reject"}:
        assert events[-1]["type"] == "RUN_ERROR"
        assert events[-1]["code"] == ("FORBIDDEN" if mode == "reject" else "INVALID_PROJECTION")
        assert host.cancelled
        return
    assert events[-1]["type"] == "RUN_FINISHED"
    starts = [event for event in events if event["type"] == "TEXT_MESSAGE_START"]
    assert len(starts) == 1
    contents = [event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"]
    assert contents == (["he", "llo world"] if mode == "rewrite" else ["hello world"])
    assert not host.cancelled


@pytest.mark.parametrize("mode", ["direct", "replace", "wrap"])
async def test_business_custom_text_frames_drive_final_state(tmp_path, business_bus, mode):
    from ag_ui.core import TextMessageStartEvent, TextMessageContentEvent, TextMessageEndEvent
    from agent_gateway.extensions_v2.business_models import ProjectedFrames, ProtocolFrame

    app, host, store = make_app(tmp_path)

    async def projection(event, ops, next_handler):
        kind = event.event_input.event
        if kind not in {"chat.delta", "chat.final"}:
            return await next_handler(event)
        native = await next_handler(event) if mode != "direct" else None
        if kind == "chat.delta":
            frames = [TextMessageStartEvent(message_id="custom", role="assistant"),
                      TextMessageContentEvent(message_id="custom", delta="hello")]
        else:
            frames = [TextMessageContentEvent(message_id="custom", delta=" world"),
                      TextMessageEndEvent(message_id="custom")]
        if mode == "wrap":
            assert native.frames
            frames = [frame.payload.model_copy(deep=True) for frame in native.frames]
            for frame in frames:
                frame.message_id = "custom"
        return ProjectedFrames(tuple(ProtocolFrame(frame.type, frame) for frame in frames))

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert {event["messageId"] for event in events if "messageId" in event} == {"custom"}
    assert not host.cancelled
    saved = store.claim("alice", "thread", "inspect")
    assert saved["messages"][-1]["id"] == "custom"
    store.save("alice", "thread", saved, release=True)


@pytest.mark.parametrize("mode", ["direct", "replace", "wrap"])
async def test_business_custom_tool_frames_drive_pending_state(tmp_path, business_bus, mode):
    from ag_ui.core import ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent
    from agent_gateway.extensions_v2.business_models import ProjectedFrames, ProtocolFrame

    app, host, store = make_app(tmp_path)
    host.behavior = "tools"

    async def projection(event, ops, next_handler):
        if event.event_input.event != "chat.client_tool_request":
            return await next_handler(event)
        native = await next_handler(event) if mode != "direct" else None
        payload = event.event_input.payload
        call_id = payload["request_id"]
        frames = [ToolCallStartEvent(tool_call_id=call_id, tool_call_name="set_value",
                                    parent_message_id=""),
                  ToolCallArgsEvent(tool_call_id=call_id, delta='{"custom":true}'),
                  ToolCallEndEvent(tool_call_id=call_id)]
        if native is not None:
            frames[0].parent_message_id = native.frames[0].payload.parent_message_id
        else:
            frames[0].parent_message_id = "custom-tool-message"
        if mode == "wrap":
            frames = [frame.payload.model_copy(deep=True) for frame in native.frames]
            for frame in frames:
                if isinstance(frame, ToolCallArgsEvent):
                    frame.delta = '{"custom":true}'
        return ProjectedFrames(tuple(ProtocolFrame(frame.type, frame) for frame in frames))

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body(tools=[{"name": "set_value", "description": "set", "parameters": {}}])))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert not host.cancelled
    assert any(
        event["type"] == "TOOL_CALL_ARGS" and event.get("delta") == '{"custom":true}'
        for event in events
    )
    if mode == "direct":
        starts = [event for event in events if event["type"] == "TOOL_CALL_START"]
        assert starts and starts[0]["parentMessageId"] == "custom-tool-message"
    saved = store.claim("alice", "thread", "inspect")
    assert saved["pending"] == [{"id": "call1", "interrupt_id": "interrupt1"},
                                {"id": "call2", "interrupt_id": "interrupt2"}]
    store.save("alice", "thread", saved, release=True)


async def test_discarded_native_tool_frames_cannot_satisfy_host_pending_batch(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, store = make_app(tmp_path)
    host.behavior = "tools"

    async def projection(event, ops, next_handler):
        result = await next_handler(event)
        if event.event_input.event == "chat.client_tool_request":
            assert result.frames
            return Dropped()
        return result

    business_bus.register_event_handler("gateway.event_project", projection, {})
    tools = [{"name": "set_value", "description": "set", "parameters": {}}]
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body(tools=tools)))
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert events[-1]["code"] == "INVALID_PROJECTION"
    assert len(host.cancelled) == 1
    saved, active = store.load("alice", "thread")
    assert active is None and saved["blocked"] and saved["pending"] == []


@pytest.mark.parametrize("failure", ["content", "end", "tool_args", "tool_end", "parent", "run", "after_run"])
async def test_final_frame_reducer_rejects_invalid_associations(failure):
    from ag_ui.core import (TextMessageStartEvent, TextMessageContentEvent, TextMessageEndEvent,
                            ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, RunFinishedEvent)

    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    frames = {
        "content": [TextMessageContentEvent(message_id="m", delta="bad")],
        "end": [TextMessageEndEvent(message_id="m")],
        "tool_args": [ToolCallArgsEvent(tool_call_id="unknown", delta="{}")],
        "tool_end": [ToolCallEndEvent(tool_call_id="unknown")],
        "parent": [TextMessageStartEvent(message_id="m", role="assistant"),
                   TextMessageEndEvent(message_id="m"),
                   ToolCallStartEvent(tool_call_id="call1", tool_call_name="set_value", parent_message_id="wrong")],
        "run": [RunFinishedEvent(thread_id="other", run_id="r")],
        "after_run": [TextMessageStartEvent(message_id="m", role="assistant"),
                      TextMessageContentEvent(message_id="m", delta="ok"),
                      TextMessageEndEvent(message_id="m"), RunFinishedEvent(thread_id="t", run_id="r"),
                      TextMessageContentEvent(message_id="m", delta="late")],
    }[failure]
    with pytest.raises(AGUIError) as error:
        mapper.accept_frames(frames, tool_request())
    assert error.value.code == "INVALID_PROJECTION"


async def test_invalid_frame_batch_rolls_back_partial_arguments_and_only_new_calls():
    from ag_ui.core import ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent

    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    mapper.accept_frames([
        ToolCallStartEvent(tool_call_id="call1", tool_call_name="set_value", parent_message_id="m"),
        ToolCallArgsEvent(tool_call_id="call1", delta="{}"),
        ToolCallEndEvent(tool_call_id="call1"),
    ], tool_request())
    payload = tool_request("call2", "interrupt2")
    mapper.accept_frames([
        ToolCallStartEvent(tool_call_id="call2", tool_call_name="set_value", parent_message_id="m"),
        ToolCallArgsEvent(tool_call_id="call2", delta='{"value":'),
    ], payload)
    finish = [ToolCallArgsEvent(tool_call_id="call2", delta="1}"), ToolCallEndEvent(tool_call_id="call2")]
    with pytest.raises(AGUIError) as error:
        mapper.accept_frames([*finish, ToolCallEndEvent(tool_call_id="unknown")], payload)
    assert error.value.code == "INVALID_PROJECTION"
    assert mapper.calls == [{"id": "call1", "interrupt_id": "interrupt1"}]

    mapper.accept_frames(finish, payload)
    assert mapper.calls == [{"id": "call1", "interrupt_id": "interrupt1"},
                            {"id": "call2", "interrupt_id": "interrupt2"}]


@pytest.mark.parametrize("outcome", [
    None,
    {"type": "success", "pendingToolCallIds": []},
    {"type": "success", "pendingToolCallIds": ["call2", "call1"]},
])
async def test_final_frame_reducer_requires_ordered_pending_ids(outcome):
    from ag_ui.core import ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, RunFinishedEvent

    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    mapper.accept_frames([
        ToolCallStartEvent(tool_call_id="call1", tool_call_name="set_value", parent_message_id="m"),
        ToolCallArgsEvent(tool_call_id="call1", delta="{}"),
        ToolCallEndEvent(tool_call_id="call1"),
    ], tool_request("call1", "interrupt1"))
    extra = {} if outcome is None else {"outcome": outcome}
    with pytest.raises(AGUIError) as error:
        mapper.accept_frames([
            ToolCallStartEvent(tool_call_id="call2", tool_call_name="set_value", parent_message_id="m"),
            ToolCallArgsEvent(tool_call_id="call2", delta="{}"),
            ToolCallEndEvent(tool_call_id="call2"),
            RunFinishedEvent(thread_id="t", run_id="r", **extra),
        ], tool_request("call2", "interrupt2"))
    assert error.value.code == "INVALID_PROJECTION"


async def test_final_frame_reducer_accepts_matching_pending_ids():
    from ag_ui.core import ToolCallStartEvent, ToolCallArgsEvent, ToolCallEndEvent, RunFinishedEvent

    mapper = EventMapper("t", "r", "execution", [{"name": "set_value"}])
    mapper.accept_frames([
        ToolCallStartEvent(tool_call_id="call1", tool_call_name="set_value", parent_message_id="m"),
        ToolCallArgsEvent(tool_call_id="call1", delta="{}"),
        ToolCallEndEvent(tool_call_id="call1"),
    ], tool_request("call1", "interrupt1"))
    mapper.accept_frames([
        ToolCallStartEvent(tool_call_id="call2", tool_call_name="set_value", parent_message_id="m"),
        ToolCallArgsEvent(tool_call_id="call2", delta="{}"),
        ToolCallEndEvent(tool_call_id="call2"),
        RunFinishedEvent(
            thread_id="t", run_id="r",
            outcome={"type": "success", "pendingToolCallIds": ["call1", "call2"]},
        ),
    ], tool_request("call2", "interrupt2"))
    assert [call["id"] for call in mapper.calls] == ["call1", "call2"]


async def test_business_delivery_has_real_consumer(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, _, _ = make_app(tmp_path)
    projected = []

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.delta":
            return Dropped()
        return await next_handler(event)

    async def projection(event, ops, next_handler):
        projected.append(event.event_input.event)
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert "chat.delta" not in projected
    assert [event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"] == ["hello world"]
    assert events[-1]["type"] == "RUN_FINISHED"


async def test_business_delivery_cannot_drop_terminal_payload(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, _, _ = make_app(tmp_path)

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "execution.status":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "INVALID_PROJECTION"


async def test_business_delivery_may_drop_final_text(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, _, _ = make_app(tmp_path)

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.final":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    # chat.final is not the execution outcome: dropping it only loses the suffix
    # the host repeats, and the execution outcome still ends the stream.
    assert events[-1]["type"] == "RUN_FINISHED"
    assert [event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"] == ["hello"]


async def test_business_delivery_cannot_drop_client_tool_request(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)
    host.behavior = "tools"

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.client_tool_request":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    tools = [{"name": "set_value", "description": "Set form value", "parameters": {"type": "object"}}]
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body(tools=tools)))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "INVALID_PROJECTION"
    assert host.cancelled


@pytest.mark.parametrize("payload", [
    {"event_type": "chat.error", "error": "late execution failure"},
    {"event_type": "runtime.error", "error": "runtime failed"},
    {"error": "failure without event type"},
    {"event_type": "chat.ask_user_question"},
    {"event_type": "execution.status", "state": "failed"},
])
async def test_business_delivery_cannot_hide_host_failure(tmp_path, business_bus, payload):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        host.inputs.append((principal, sid, request_id, params))
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"request_id": request_id, **payload}

    host.stream = stream

    async def delivery(event, ops, next_handler):
        if event.event_input.payload.get("state") == "accepted":
            return await next_handler(event)
        return Dropped()

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "INVALID_PROJECTION"
    assert not any(event["type"] == "RUN_FINISHED" for event in events)


@pytest.mark.parametrize("payload", [
    {"event_type": "chat.error", "error": "late execution failure"},
    {"event_type": "runtime.error", "error": "runtime failed"},
    {"error": "failure without event type"},
    {"event_type": "chat.ask_user_question"},
    {"event_type": "execution.status", "state": "failed"},
])
async def test_business_projection_cannot_hide_host_failure(tmp_path, business_bus, payload):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        host.inputs.append((principal, sid, request_id, params))
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"request_id": request_id, **payload}

    host.stream = stream

    async def projection(event, ops, next_handler):
        if event.event_input.payload.get("state") == "accepted":
            return await next_handler(event)
        return Dropped()

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "INVALID_PROJECTION"
    assert not any(event["type"] == "RUN_FINISHED" for event in events)
    assert host.cancelled


async def test_business_projection_dropped_invalid_payload_fails_closed(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"event_type": "chat.delta", "content": 123}

    host.stream = stream

    async def projection(event, ops, next_handler):
        if event.event_input.payload.get("state") == "accepted":
            return await next_handler(event)
        return Dropped()

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "HOST_PROTOCOL_ERROR"


@pytest.mark.parametrize("payload", [
    {"event_type": "chat.error", "error": "late execution failure"},
    {"event_type": "runtime.error", "error": "runtime failed"},
    {"event_type": "chat.client_tool_request"},
])
async def test_business_projection_empty_frames_cannot_hide_host_failure(tmp_path, business_bus, payload):
    from agent_gateway.extensions_v2.business_models import ProjectedFrames

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"request_id": request_id, **payload}

    host.stream = stream

    async def projection(event, ops, next_handler):
        if event.event_input.payload.get("state") == "accepted":
            return await next_handler(event)
        return ProjectedFrames(())

    business_bus.register_event_handler("gateway.event_project", projection, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "INVALID_PROJECTION"
    assert not any(event["type"] == "RUN_FINISHED" for event in events)
    assert host.cancelled


async def test_business_delivery_dropping_intermediate_delta_fails_closed(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        host.inputs.append((principal, sid, request_id, params))
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"event_type": "chat.delta", "content": "he"}
        yield {"event_type": "chat.delta", "content": "llo"}
        yield {"event_type": "chat.final", "content": "hello world"}
        yield {"event_type": "execution.status", "request_id": request_id,
               "state": "completed", "pending_client_tools": []}

    host.stream = stream

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.delta" and event.event_input.payload.get("content") == "he":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    # The mapper only advances through projection, so a dropped delta leaves the
    # streamed text out of sync with the host final and the run fails closed.
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "HOST_PROTOCOL_ERROR"
    assert host.cancelled


async def test_business_delivery_dropped_late_delta_after_terminal_fails_closed(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"event_type": "chat.delta", "content": "hi"}
        yield {"event_type": "chat.final", "content": "hi"}
        yield {"event_type": "execution.status", "request_id": request_id,
               "state": "completed", "pending_client_tools": []}
        yield {"event_type": "chat.delta", "content": "late"}

    host.stream = stream

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.delta" and event.event_input.payload.get("content") == "late":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "HOST_PROTOCOL_ERROR"


async def test_business_delivery_dropped_delta_after_final_fails_closed(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"event_type": "chat.final", "content": "done"}
        yield {"event_type": "chat.delta", "content": "late"}

    host.stream = stream

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.delta":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "HOST_PROTOCOL_ERROR"


async def test_business_delivery_dropped_conflicting_final_fails_closed(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Dropped

    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        yield {"event_type": "execution.status", "request_id": request_id, "state": "accepted"}
        yield {"event_type": "chat.delta", "content": "hello"}
        yield {"event_type": "chat.final", "content": "different"}

    host.stream = stream

    async def delivery(event, ops, next_handler):
        if event.event_input.event == "chat.final":
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "HOST_PROTOCOL_ERROR"


@pytest.mark.parametrize("plan", ["other", "list", "empty"])
async def test_business_delivery_ignores_rewritten_targets(tmp_path, business_bus, plan):
    from agent_gateway.extensions_v2.business_models import DeliveryPlan, RecipientSpec

    app, _, _ = make_app(tmp_path)

    async def delivery(event, ops, next_handler):
        if plan == "empty":
            return DeliveryPlan(())
        if plan == "list":
            return DeliveryPlan(list(event.event_input.targets))
        return DeliveryPlan((RecipientSpec("ag-ui", "other-run", "thread"),))

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert "".join(
        event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"
    ) == "hello world"


async def test_business_delivery_rejection_fails_the_run(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import Rejected

    app, _, _ = make_app(tmp_path)

    async def delivery(event, ops, next_handler):
        return Rejected("FORBIDDEN", "delivery rejected")

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "FORBIDDEN"
    assert events[-1]["message"] == "delivery rejected"


async def test_business_delivery_ignores_rewritten_input(tmp_path, business_bus):
    from openjiuwen.core.events import Event

    app, _, _ = make_app(tmp_path)

    async def delivery(event, ops, next_handler):
        value = replace(event.event_input, payload={"event_type": "chat.delta", "content": "masked"})
        return await next_handler(Event(event.event_type, value))

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    # A rewritten event or payload cannot take effect: the original input is used.
    assert events[-1]["type"] == "RUN_FINISHED"
    assert "".join(
        event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"
    ) == "hello world"
    assert "masked" not in str(events)


async def test_business_delivery_ignores_lifecycle_frames(tmp_path, business_bus):
    app, _, _ = make_app(tmp_path)
    seen = []

    async def delivery(event, ops, next_handler):
        seen.append(event.event_input.event)
        return await next_handler(event)

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    # Lifecycle frames never enter the boundary: only host events are decided.
    assert seen == ["chat.delta", "chat.final", "execution.status"]


async def test_business_delivery_invalid_result_rejected(tmp_path, business_bus):
    app, _, _ = make_app(tmp_path)

    async def delivery(event, ops, next_handler):
        return object()

    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    # The runtime owns the rejection: no local fallback branch remains here.
    assert events[-1]["type"] == "RUN_ERROR"
    assert events[-1]["code"] == "INTERNAL_ERROR"
    assert events[-1]["message"] == "invalid business result"


async def test_direct_response_delivery_drop_does_not_record_assistant_message(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DirectResponse, Dropped

    app, _, store = make_app(tmp_path)
    seen = []

    async def normalize(event, ops, next_handler):
        return DirectResponse("direct reply")

    async def delivery(event, ops, next_handler):
        seen.append((event.event_input.event, event.event_input.options))
        return Dropped()

    business_bus.register_event_handler("gateway.message_normalize", normalize, {})
    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_FINISHED"]
    assert [event for event, _ in seen] == ["chat.final"] * 3
    thread, active = store.load("alice", "thread")
    assert active is None
    assert [message["role"] for message in thread["messages"]] == ["user"]


async def test_direct_response_empty_targets_are_ignored(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DeliveryPlan, DirectResponse

    app, _, store = make_app(tmp_path)

    async def normalize(event, ops, next_handler):
        return DirectResponse("direct reply")

    async def delivery(event, ops, next_handler):
        return DeliveryPlan(())

    business_bus.register_event_handler("gateway.message_normalize", normalize, {})
    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert [event["type"] for event in events] == [
        "RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END", "RUN_FINISHED",
    ]
    thread, active = store.load("alice", "thread")
    assert active is None
    assert [message["role"] for message in thread["messages"]] == ["user", "assistant"]


@pytest.mark.parametrize("decision", ["drop", "allow"])
async def test_direct_response_text_frames_are_decided_per_frame(tmp_path, business_bus, decision):
    from agent_gateway.extensions_v2.business_models import DirectResponse, Dropped

    app, _, _ = make_app(tmp_path)
    seen = []

    async def normalize(event, ops, next_handler):
        return DirectResponse("direct reply")

    async def delivery(event, ops, next_handler):
        seen.append(event.event_input.options.get("frame_types"))
        return Dropped() if decision == "drop" else await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalize, {})
    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert seen == [
        ("TEXT_MESSAGE_START",), ("TEXT_MESSAGE_CONTENT",), ("TEXT_MESSAGE_END",),
    ]
    types = [event["type"] for event in events]
    if decision == "drop":
        assert types == ["RUN_STARTED", "RUN_FINISHED"]
    else:
        assert types == ["RUN_STARTED", "TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT",
                         "TEXT_MESSAGE_END", "RUN_FINISHED"]


@pytest.mark.parametrize(
    "dropped_frame", ["TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"],
)
async def test_direct_response_partial_frame_drop_suppresses_whole_message(
    tmp_path, business_bus, dropped_frame,
):
    from agent_gateway.extensions_v2.business_models import DirectResponse, Dropped

    app, _, store = make_app(tmp_path)
    seen = []

    async def normalize(event, ops, next_handler):
        return DirectResponse("direct reply")

    async def delivery(event, ops, next_handler):
        frame_types = event.event_input.options.get("frame_types")
        seen.append(frame_types)
        if frame_types == (dropped_frame,):
            return Dropped()
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalize, {})
    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    # All three decisions are collected before anything is sent, so dropping a
    # single frame suppresses the whole message instead of orphaning the others.
    assert seen == [
        ("TEXT_MESSAGE_START",), ("TEXT_MESSAGE_CONTENT",), ("TEXT_MESSAGE_END",),
    ]
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_FINISHED"]
    thread, active = store.load("alice", "thread")
    assert active is None
    assert [message["role"] for message in thread["messages"]] == ["user"]


async def test_direct_response_frame_rejection_sends_no_frame(tmp_path, business_bus):
    from agent_gateway.extensions_v2.business_models import DirectResponse, Rejected

    app, _, store = make_app(tmp_path)

    async def normalize(event, ops, next_handler):
        return DirectResponse("direct reply")

    async def delivery(event, ops, next_handler):
        if event.event_input.options.get("frame_types") == ("TEXT_MESSAGE_END",):
            return Rejected("FORBIDDEN", "delivery rejected")
        return await next_handler(event)

    business_bus.register_event_handler("gateway.message_normalize", normalize, {})
    business_bus.register_event_handler("gateway.delivery_decide", delivery, {})
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    # The rejected plan ends the run with a protocol error before any frame is
    # sent, so no orphaned frame reaches the client.
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert events[-1]["code"] == "FORBIDDEN"
    thread, active = store.load("alice", "thread")
    assert active is None
    assert [message["role"] for message in thread["messages"]] == []


async def test_no_handler_delivery_matches_baseline_stream(tmp_path, business_bus):
    app, _, store = make_app(tmp_path)
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"
    assert events[-1]["outcome"]["type"] == "success"
    assert "".join(
        event["delta"] for event in events if event["type"] == "TEXT_MESSAGE_CONTENT"
    ) == "hello world"
    thread, active = store.load("alice", "thread")
    assert active is None
    assert [message["role"] for message in thread["messages"]] == ["user", "assistant"]


async def test_no_handler_execution_error_matches_baseline(tmp_path, business_bus):
    app, host, _ = make_app(tmp_path)

    async def stream(principal, sid, request_id, params):
        yield {}
        raise RuntimeError("host failed")

    host.stream = stream
    async with client(app) as http:
        events = decode(await http.post(RUN_PATH, json=body()))
    assert [event["type"] for event in events] == ["RUN_STARTED", "RUN_ERROR"]
    assert events[-1]["code"] == "INTERNAL_ERROR"
    assert events[-1]["message"] == "Gateway execution failed"
    assert host.cancelled

