# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Regression tests for Runtime routing errors and reverse RPC affinity."""

import json
from unittest.mock import AsyncMock

import httpx
import pytest
from e2a.agent_models import AgentResponseChunk
from e2a.models import E2AEnvelope
from e2a.wire_codec import encode_agent_chunk_for_wire

from agent_gateway.extensions.runtime_management_extension import runtime_routed_client as routed
from agent_gateway.southbound.contracts import TransportKind
from agent_gateway.southbound.control.interfaces import TargetRequest
from agent_gateway.southbound.control.runtime import (
    FatalRouteError,
    RetryableRouteError,
    RouteResult,
    RuntimeSessionRouteClient,
    _error_from_response,
    connection_target_from_route,
)
from agent_gateway.southbound.data.http_sse import HttpSseConnection


async def test_runtime_lookup_preserves_route_identity():
    runtime = AsyncMock()
    result = RouteResult("https://pod1:8080/sse", "pod-1", "r", "dep", "bind", 2)
    runtime.route.return_value = result
    client = routed.RuntimeRoutedAgentClient(route_client=runtime, http_client=AsyncMock())

    endpoint, route_id = await client._pod_router.lookup(TargetRequest("s", "r", "g", "b", "u"))

    runtime.route.assert_awaited_once_with(session_id="s", request_id="r", group_id="g", bot_id="b", user_id="u")
    assert route_id == "r"
    target = connection_target_from_route(result)
    assert target.transport is TransportKind.HTTP_SSE
    assert endpoint == target.endpoint == "https://pod1:8080"
    assert target.instance_id == "pod-1"
    assert target.binding is not None
    assert target.binding.mtls_binding_epoch == 2


@pytest.mark.parametrize(
    ("status", "body", "expected_type", "expected_code"),
    [
        (429, {}, RetryableRouteError, "TRANSPORT"),
        (429, {"error_code": "TRANSPORT"}, RetryableRouteError, "TRANSPORT"),
        (429, {"error_code": "VALIDATION"}, FatalRouteError, "VALIDATION"),
        (429, {"error_code": "CONFIG_NOT_FOUND"}, FatalRouteError, "CONFIG_NOT_FOUND"),
        (429, {"error_code": "UNKNOWN"}, RetryableRouteError, "UNKNOWN"),
        (503, {}, RetryableRouteError, "TRANSPORT"),
        (400, {}, FatalRouteError, "VALIDATION"),
    ],
)
def test_route_error_preserves_explicit_business_codes(status, body, expected_type, expected_code):
    response = httpx.Response(status, headers={"Retry-After": "2"})
    error = _error_from_response(response, body)
    assert isinstance(error, expected_type)
    assert error.code == expected_code
    assert error.retry_after == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"not-json", b"{}"])
async def test_http_429_without_business_code_retries_route(body):
    requests = []

    def respond(request):
        requests.append(request)
        if len(requests) == 1:
            return httpx.Response(429, content=body, headers={"Retry-After": "0"})
        return httpx.Response(200, json={
            "ok": True, "rawdata": {"pod_id": "pod-1", "pod_sse_url": "http://pod1/sse"},
        })

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        route = RuntimeSessionRouteClient(http_client=http)
        client = routed.RuntimeRoutedAgentClient(route_client=route, http_client=AsyncMock())
        base_url, _ = await client._pod_router.lookup(TargetRequest(
            session_id="s1", group_id="g", bot_id="b", request_id="r", user_id="u",
        ))
    assert base_url == "http://pod1"
    assert len(requests) == 2
    assert [json.loads(request.content) for request in requests] == [
        {"type": "route", "metadata": {
            "session_id": "s1", "bot_id": "b",
            "request_id": "r", "user_id": "u", "extra": {"group_id": "g"},
        }, "rawdata": {}}
    ] * 2


@pytest.fixture
async def stream_client(monkeypatch):
    monkeypatch.setattr(routed, "authorize_agent", AsyncMock(return_value=("g", "b", "u")))
    monkeypatch.setattr(routed, "apply_invoke_ids_to_envelope", lambda envelope: None)
    route, pod = AsyncMock(), AsyncMock()
    async with httpx.AsyncClient(transport=httpx.MockTransport(pod)) as http:
        connection = HttpSseConnection(http_client=http)
        client = routed.RuntimeRoutedAgentClient(
            route_client=route, http_client=connection, touch_interval_seconds=0,
        )
        await client.connect("unused")
        try:
            yield client, route, pod
        finally:
            await client.disconnect()
            await connection.disconnect()


def _chat_stream(client, method="chat.send"):
    return client.send_request_stream(E2AEnvelope(
        method=method, request_id="r", session_id="s", channel="web", agent_ref={"bot_id": "b"},
    ))


async def test_stream_retry_keeps_business_id_and_touches_only_new_route(stream_client):
    client, route, pod = stream_client
    route.route.side_effect = [
        RouteResult("http://pod-a/sse", "a", "route-a"),
        RouteResult("http://pod-b/sse", "b", "route-b"),
    ]
    pod.side_effect = [
        httpx.ConnectError("unsent"),
        httpx.Response(200, text='data: {"ok": true, "request_id": "r", "payload": {"pod": "b"}}\n\n'),
    ]

    # The transport drops B's frame if the failed stream's cancellation marker survives.
    assert [chunk.payload async for chunk in _chat_stream(client)] == [{"pod": "b"}]
    first, retry = route.route.await_args_list
    assert first.kwargs["request_id"] == "r"
    assert retry.kwargs["request_id"] and retry.kwargs["request_id"] != "r"
    requests = [call.args[0] for call in pod.await_args_list]
    assert [(req.url.host, req.headers["X-Request-Id"]) for req in requests] == [("pod-a", "r"), ("pod-b", "r")]
    route.touch.assert_awaited_once_with(session_id="s", request_id="route-b")


async def test_stream_does_not_replay_after_first_chunk(stream_client):
    client, route, pod = stream_client
    route.route.return_value = RouteResult("http://pod-a/sse", "a", "route-a")

    class InterruptedStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            chunk = AgentResponseChunk("r", "web", payload={"part": 1}, is_complete=False)
            frame = encode_agent_chunk_for_wire(chunk, response_id="one", sequence=0)
            yield f"data: {json.dumps(frame)}\n\n".encode()
            raise httpx.ReadError("lost stream")

    # A read error on chat.resume would be retryable before the first chunk.
    pod.side_effect = lambda request: httpx.Response(200, stream=InterruptedStream())
    stream = _chat_stream(client, "chat.resume")
    assert (await anext(stream)).payload == {"part": 1}
    with pytest.raises(httpx.ReadError, match="lost stream"):
        await anext(stream)
    route.route.assert_awaited_once()
    pod.assert_awaited_once()
    route.touch.assert_awaited_once_with(session_id="s", request_id="route-a")


async def test_stream_failed_reroute_still_touches_first_route(stream_client, monkeypatch):
    client, route, pod = stream_client
    clear = AsyncMock(wraps=client._http.clear_stream_cancelled)
    monkeypatch.setattr(client._http, "clear_stream_cancelled", clear)

    async def select(**kwargs):
        if route.route.await_count == 1:
            return RouteResult("http://pod-a/sse", "a", "route-a")
        clear.assert_awaited_once_with("r")
        raise FatalRouteError("reroute failed", code="CONFIG_NOT_FOUND")

    route.route.side_effect = select
    pod.side_effect = httpx.ConnectError("unsent")
    with pytest.raises(FatalRouteError, match="reroute failed"):
        await anext(_chat_stream(client))
    pod.assert_awaited_once()
    route.touch.assert_awaited_once_with(session_id="s", request_id="route-a")


def _reply(session_id, rpc_id=1):
    return E2AEnvelope(
        method="acp.tool_response",
        request_id="reply-1",
        session_id=session_id,
        params={"jsonrpc_id": rpc_id},
    )


def _client(monkeypatch):
    monkeypatch.setattr(routed, "authorize_agent", AsyncMock(return_value=None))
    http = AsyncMock()
    client = routed.RuntimeRoutedAgentClient(route_client=AsyncMock(), http_client=http)
    client._connected = True
    return client, http


@pytest.mark.asyncio
async def test_reverse_rpc_ambiguous_fallback_preserves_other_sessions(monkeypatch):
    client, http = _client(monkeypatch)
    origins = {("s1", "1"): "http://pod1", ("s2", "1"): "http://pod2"}
    for key, base in origins.items():
        client._rpc_origins.remember(key, base)
    with pytest.raises(RuntimeError, match="ambiguous"):
        await client.send_request(_reply("missing"))
    http.send_request.assert_not_awaited()
    assert {key: origin.base_url for key, origin in client._rpc_origins._entries.items()} == origins


@pytest.mark.asyncio
@pytest.mark.parametrize("rpc_id", [0, 1])
async def test_reverse_rpc_exact_match_keeps_same_id_in_other_session(monkeypatch, rpc_id):
    client, http = _client(monkeypatch)
    client._rpc_origins.remember(("s1", str(rpc_id)), "http://pod1")
    client._rpc_origins.remember(("s2", str(rpc_id)), "http://pod2")
    envelope = _reply("s2", rpc_id)
    await client.send_request(envelope)
    http.send_request.assert_awaited_once_with(envelope, base_url="http://pod2", timeout=None)
    assert list(client._rpc_origins._entries) == [("s1", str(rpc_id))]


@pytest.mark.asyncio
async def test_reverse_rpc_unique_fallback_remains_compatible(monkeypatch):
    client, http = _client(monkeypatch)
    client._rpc_origins.remember(("synthetic-session", "1"), "http://pod1")
    envelope = _reply(None)
    await client.send_request(envelope)
    http.send_request.assert_awaited_once_with(envelope, base_url="http://pod1", timeout=None)
    assert client._rpc_origins._entries == {}


@pytest.mark.asyncio
async def test_reverse_rpc_missing_origin_does_not_send(monkeypatch):
    client, http = _client(monkeypatch)
    with pytest.raises(RuntimeError, match="unavailable"):
        await client.send_request(_reply("missing"))
    http.send_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_runtime_session_request_protocol():
    requests = []

    def respond(request):
        requests.append((request.url.path, json.loads(request.content)))
        if request.url.path.endswith("/route"):
            rawdata = {
                "pod_id": "pod-1", "pod_sse_url": "http://pod1/sse",
                "mtls_deployment_id": "deployment", "mtls_binding_id": "binding",
                "mtls_binding_epoch": 3,
            }
        elif request.url.path.endswith("/touch"):
            rawdata = {"touched": True}
        else:
            rawdata = {"action": "rebound"}
        return httpx.Response(200, json={"ok": True, "rawdata": rawdata})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        route = RuntimeSessionRouteClient(http_client=http)
        result = await route.route(session_id="s", group_id="g", bot_id="b",
                                   request_id="r", user_id="u")
        assert (result.mtls_deployment_id, result.mtls_binding_id,
                result.mtls_binding_epoch) == ("deployment", "binding", 3)
        assert await route.touch(session_id="s", request_id="t")
        await route.rebind(from_session_id="s", to_session_id="new", request_id="x")
        await route.rebind(from_session_id="s", to_session_id=None, request_id="y")

    assert requests == [
        ("/api/session/route", {"type": "route", "metadata": {
            "session_id": "s", "bot_id": "b", "user_id": "u", "request_id": "r",
            "extra": {"group_id": "g"},
        }, "rawdata": {}}),
        ("/api/session/touch", {"type": "touch", "metadata": {
            "session_id": "s", "request_id": "t",
        }, "rawdata": {}}),
        ("/api/session/rebind", {"type": "rebind", "metadata": {
            "session_id": "s", "request_id": "x",
        }, "rawdata": {"to": "new"}}),
        ("/api/session/rebind", {"type": "rebind", "metadata": {
            "session_id": "s", "request_id": "y",
        }, "rawdata": {"to": ""}}),
    ]
