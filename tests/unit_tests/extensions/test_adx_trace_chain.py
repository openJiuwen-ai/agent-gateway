"""ADX create/wait/delete carry the caller business trace end to end."""

import asyncio
import json
from dataclasses import replace
from uuid import UUID

import httpx
import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from agent_gateway import telemetry
from agent_gateway.common.log_masking.infra_utils import masked_with_fp
from agent_gateway.extensions.adx.control_client import AdxControlClient, AdxControlError, AdxCreateTimeout
from agent_gateway.extensions.agentos.agentos_router.backend import AgentNotVisibleError
from tests.unit_tests.extensions.test_adx_router import _config, _router
from tests.unit_tests.extensions.test_adx_router_network import _network, _request

TRACE_HEX = "6a945399111141118111111111111111"
TRACEPARENT = f"00-{TRACE_HEX}-{'b' * 16}-01"


@pytest.mark.asyncio
async def test_detached_create_invoke_and_delete_forward_trace(monkeypatch, tmp_path, exporter):
    config = _config(monkeypatch)
    created = False
    requests = []

    def handle(request):
        nonlocal created
        requests.append(request)
        if request.method == "GET":
            rows = [{"id": "test-alice", "tenant_id": "appliance", "status": "running"}]
            return httpx.Response(200, json=rows if created else [])
        if request.method == "POST" and request.url.path.endswith("/environments"):
            created = True
            return httpx.Response(200, json={"environmentId": "test-alice"})
        return httpx.Response(200, json={"success": True})

    client = AdxControlClient(config, transport=httpx.MockTransport(handle))
    try:
        info = await client.create_sandbox(
            namespace="test", name="alice", workspace=str(tmp_path),
            runtime_spec={"rootfs": {"imageurl": "registry.example/agent:1"}},
            trace_id=TRACE_HEX,
        )
        assert info.metadata["trace_id"] == TRACE_HEX

        await client.invoke("test-alice", "cmd.run", {}, trace_id=TRACE_HEX)
        await client.delete_sandbox("test-alice", trace_id=TRACE_HEX)
    finally:
        await client.close()

    assert all(request.headers["traceparent"].split("-")[1] == TRACE_HEX for request in requests)
    assert all(request.headers["x-trace-id"] == TRACE_HEX for request in requests)
    parents = {(f"{s.context.trace_id:032x}", f"{s.context.span_id:016x}"): s.name
               for s in exporter.get_finished_spans()}
    assert [parents[tuple(r.headers["traceparent"].split("-")[1:3])] for r in requests] == [
        "adx.control.request", "adx.control.request", "adx.environment.wait",
        "adx.control.invoke", "adx.control.request",
    ]
    # ADX replay identity stays independent of the business trace.
    create, = (r for r in requests if r.url.path.endswith("/environments"))
    assert create.headers["x-request-id"].startswith("create-")


@pytest.fixture
async def exporter(monkeypatch):
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.delenv("OTEL_ENABLED", raising=False)
    monkeypatch.delenv("OTEL_TRACES_SAMPLER", raising=False)
    runtime = telemetry.configure_gateway_telemetry(
        {"telemetry": {"enabled": True, "exporter": "none"}})
    sink = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(sink))
    try:
        yield sink
    finally:
        await telemetry.shutdown_gateway_telemetry()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,body,expected", [
    (200, {"code": 200, "data": None}, "success"),
    (200, {"success": True}, "success"),
    (200, {"success": False}, None),
    (202, {"success": True}, None),
    (404, {}, None),
])
async def test_delete_reports_only_confirmed_cleanup(monkeypatch, exporter, status, body, expected):
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
    client = AdxControlClient(_config(monkeypatch), transport=transport)
    try:
        with (
            telemetry.trace_operation("gw.agent.delete", root=True) as operation,
            telemetry.bind_cleanup_trace(operation),
        ):
            await client.delete_sandbox("test-alice")
            assert telemetry.get_cleanup_result("frontend.delete") == expected
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_retirement_wait_aggregates_queries_but_traces_delete(monkeypatch, exporter):
    router, _ = _router(_config(monkeypatch))
    api = router.test_api
    api.environments["old"] = {"id": "old", "tenant_id": "appliance", "status": "running"}

    async def fail_first_query(response):
        if len(api.requests) == 1:
            response.status_code = 503

    router._control.http.event_hooks["response"].append(fail_first_query)
    router._probe_settings = replace(router._probe_settings, wait_running_interval_seconds=0.1)
    try:
        async with router._sandbox_lifecycle("alice") as lifecycle:
            router._fence_retired_instance(lifecycle, "old")
            lifecycle.delete_retry_at = 0
            with telemetry.trace_operation("gw.agent.create") as create:
                await router._wait_for_retired_sandbox(lifecycle, asyncio.get_running_loop().time() + 5)
                assert telemetry.current_request_trace() is create
    finally:
        await router.shutdown()

    assert [r.method for r in api.requests] == ["GET", "GET", "DELETE", "GET"]
    first, retry, delete, last = api.requests
    for query in (first, retry, last):
        _, trace_id, _, flags = query.headers["traceparent"].split("-")
        assert trace_id == UUID(query.headers["x-trace-id"]).hex == create.trace_id
        assert flags == "00"
    request, wait, parent = exporter.get_finished_spans()
    assert wait.name == "gw.agent.retire.wait" and wait.parent.span_id == parent.context.span_id
    assert wait.attributes["poll.count"] == 3 and wait.attributes["gateway.outcome"] == "success"
    assert wait.attributes["poll.last_error"] == "HTTP 503"
    assert request.name == "adx.control.request" and request.parent.span_id == wait.context.span_id
    assert delete.url.path == "/api/environment/v1/environments/old"
    assert request.attributes["adx.path"] == "/api/environment/v1/environments/{environment}"
    assert delete.headers["traceparent"] == f"00-{create.trace_id}-{request.context.span_id:016x}-01"


@pytest.mark.asyncio
async def test_delivery_wait_and_web_proxy_share_masked_environment(tmp_path, monkeypatch, exporter):
    async with _network(tmp_path, monkeypatch) as (router, messages, _, _):
        owner = telemetry.start_request_trace("request", "chat.send", channel="web", connection_id="c")
        with telemetry.bind_request_trace(owner):
            assert (await router.send_request(_request())).ok
            runtime = await router._resolve_agent(_request())
        owner.finish("success")
        target = messages[-1]["channel_context"]["sandbox_id"]
        assert "alice" in target and "_gateway_trace_target" not in messages[-1]
        reused = next(event for event in owner.span.events if event.name == "agent.reused")
        expected = masked_with_fp(target)
        assert "alice" not in expected and reused.attributes["instance_id"] == expected
        spans = exporter.get_finished_spans()
        entry, = (s for s in spans if s.name == "gw.session.message")
        delivery, = (s for s in spans if s.name == "gw.e2a.request")
        waits = [s for s in spans if s.name == "adx.environment.wait"]
        assert waits
        for span in (entry, delivery, *waits):
            assert span.attributes["environment.id"] == expected
        assert delivery.attributes["agent_type"] == "jiuwenswarm"

        # Expose a test Web endpoint on the same running sandbox.
        router._agent_manager._runtimes[runtime.key].info.metadata["web_port"] = 18789
        for protocol in ("http", "ws"):
            with telemetry.trace_operation("gw.web_proxy.request", root=True) as proxy:
                assert await router.resolve_web_endpoint("alice", "jiuwenswarm", protocol)
            assert proxy.span.attributes["environment.id"] == expected
        with telemetry.trace_operation("gw.session.message", root=True) as unrelated:
            assert await router.resolve_web_endpoint("alice", "jiuwenswarm", "http")
        assert "environment.id" not in unrelated.span.attributes


@pytest.mark.asyncio
async def test_rejected_replacement_refreshes_startup_trace(tmp_path, monkeypatch, exporter):
    async with _network(tmp_path, monkeypatch) as (router, _, _, _):
        assert (await router.send_request(_request(rid="initial"))).ok
        assert await router.delete_agent("alice", "jiuwenswarm")
        send = router._control.http.send
        rejected = []

        async def rate_limit(request, **kwargs):
            if request.method == "POST":
                rejected.append(request)
                return httpx.Response(429, json={"error": {"code": "RATE_LIMITED"}}, request=request)
            return await send(request, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(router._control.http, "send", rate_limit)
            patch.setattr("agent_gateway.extensions.agentos.agentos_router.router_client.jittered_delay", lambda _: 0)
            assert not (await router.send_request(_request(rid="A"))).ok

        router.test_api.requests.clear()
        assert (await router.send_request(_request(rid="B"))).ok
        created, = (r for r in router.test_api.requests if r.method == "POST")
        assert created.headers["x-request-id"] != rejected[-1].headers["x-request-id"]
        startup = json.loads(created.content)["env"]["TRACEPARENT"]
        assert startup.split("-")[1] == created.headers["traceparent"].split("-")[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_on", ["GET", "POST"])
@pytest.mark.parametrize("method,flags", [("chat.send", "01"), ("session.list", "00")])
async def test_resumed_create_uses_resuming_request_trace(tmp_path, monkeypatch, exporter, method, flags, cancel_on):
    """The first POST owns startup context. A replay must preserve its exact body."""
    async with _network(tmp_path, monkeypatch) as (router, messages, handshakes, _):
        interrupted = None
        send = router._control.http.send

        async def lose_first_response(request, **kwargs):
            nonlocal interrupted
            if request.method == cancel_on and interrupted is None:
                interrupted = request
                raise asyncio.CancelledError
            return await send(request, **kwargs)

        monkeypatch.setattr(router._control.http, "send", lose_first_response)
        first = telemetry.start_request_trace("A", "chat.send", channel="web", connection_id="c")
        with telemetry.bind_request_trace(first), pytest.raises(asyncio.CancelledError):
            await router.send_request(_request(rid="A"))
        first.finish("cancelled")
        assert interrupted is not None
        router.test_api.requests.clear()

        second = telemetry.start_request_trace("B", method, channel="web", connection_id="c")
        envelope = _request(rid="B")
        envelope.method = method
        with telemetry.bind_request_trace(second):
            assert (await router.send_request(envelope)).ok
        second.finish("success")

        replay, = (r for r in router.test_api.requests if r.method == "POST")
        if cancel_on == "POST":
            assert interrupted.content == replay.content
            assert interrupted.headers["x-request-id"] == replay.headers["x-request-id"]
            assert interrupted.headers["traceparent"].split("-")[1] == first.trace_id
            assert json.loads(interrupted.content)["env"]["TRACEPARENT"].split("-")[1] == first.trace_id
        assert first.trace_id != second.trace_id
        exported = {f"{s.context.span_id:016x}": s.name for s in exporter.get_finished_spans()
                    if s.context.trace_id == int(second.trace_id, 16)}
        if cancel_on == "GET":
            _, tid, parent, sampled = json.loads(replay.content)["env"]["TRACEPARENT"].split("-")
            assert tid == second.trace_id
            assert int(sampled, 16) & 1
            assert exported[parent] == "gw.agent.create"
        # Creation is traced even for session.list. Its handshake and delivery stay unsampled.
        assert handshakes[0][1]["traceparent"].endswith(f"-{flags}")
        assert int(messages[0]["traceparent"][-2:], 16) & 1 == int(flags, 16)
        for request in router.test_api.requests:
            _, trace_id, parent_id, sampled = request.headers["traceparent"].split("-")
            assert trace_id == UUID(request.headers["x-trace-id"]).hex == second.trace_id
            if sampled == "00":
                assert flags == "00" and request.method == "GET"
            else:
                assert sampled == "01"
                assert exported[parent_id] in {"adx.control.request", "adx.environment.wait"}


@pytest.mark.asyncio
async def test_background_read_keeps_startup_parent_but_not_delivery(tmp_path, monkeypatch, exporter):
    async with _network(tmp_path, monkeypatch) as (router, messages, handshakes, _):
        with telemetry.unsampled_background_trace("gw.git.diff.poll", channel="web"):
            query = _request()
            query.method = "project.git.diff_status"
            assert (await router.send_request(query)).ok
        await asyncio.gather(*router._background_tasks)

        body, = router.test_api.creates
        _, tid, pid, flags = body["env"]["TRACEPARENT"].split("-")
        assert int(flags, 16) & 1
        spans = exporter.get_finished_spans()
        create, = (s for s in spans if s.name == "gw.agent.create")
        assert create.parent is None
        assert (int(tid, 16), int(pid, 16)) == (create.context.trace_id, create.context.span_id)
        assert handshakes[0][1]["traceparent"].endswith("-00")
        assert int(messages[0]["traceparent"][-2:], 16) & 1 == 0
        assert not any(s.name in {"gw.e2a.request", "gw.agent.request"} for s in spans)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_background_probe_and_pre_reconnect_are_unsampled(tmp_path, monkeypatch, exporter, enabled):
    monkeypatch.setattr(
        "agent_gateway.southbound.orchestration.managed.router._PRE_RECONNECT_MAX_DELAY_SECONDS", 0,
    )
    if not enabled:
        monkeypatch.setattr(telemetry, "_runtime", None)
    async with _network(tmp_path, monkeypatch) as (router, messages, handshakes, _):
        runtime = await router._resolve_agent(_request())
        await asyncio.gather(*router._background_tasks)  # Finish registration before counting probes.
        router._agent_manager.increment_user_connections("alice")
        requests = router.test_api.requests
        requests.clear()
        exporter.clear()

        await router._probe_ready_sandboxes_once()
        probe, = requests
        assert probe.headers["traceparent"].endswith("-00")
        requests.clear()
        info = runtime.info
        await router._schedule_pre_reconnect(
            user_id=info.user_id, agent_type=info.agent_type, session_id="",
            instance_id=info.sandbox_id,
        )
        await router._pre_reconnect_tasks[info.sandbox_id]
        (_, headers), = handshakes
        assert requests and not exporter.get_finished_spans()
        assert telemetry.current_request_trace() is None
        reconnect_id = headers["traceparent"].split("-")[1]
        assert reconnect_id != probe.headers["traceparent"].split("-")[1]
        for carrier in [headers, *(r.headers for r in requests)]:
            _, trace_id, _, flags = carrier["traceparent"].split("-")
            assert (trace_id, flags) == (reconnect_id, "00")

        if enabled:
            owner = telemetry.start_request_trace("chat", "chat.send", channel="web", connection_id="c")
            with telemetry.bind_request_trace(owner):
                assert (await router.send_request(_request(rid="chat"))).ok
            owner.finish("success")
            assert len(handshakes) == 1
            assert messages[-1]["traceparent"].split("-")[1] == owner.trace_id
            assert any(s.name == "gw.e2a.request" for s in exporter.get_finished_spans())


@pytest.mark.asyncio
async def test_user_waiting_for_background_reconnect_keeps_own_trace(tmp_path, monkeypatch, exporter):
    monkeypatch.setattr(
        "agent_gateway.southbound.orchestration.managed.router._PRE_RECONNECT_MAX_DELAY_SECONDS", 0,
    )
    async with _network(tmp_path, monkeypatch) as (router, _, handshakes, _):
        runtime = await router._resolve_agent(_request())
        router._agent_manager.increment_user_connections("alice")
        started, release = asyncio.Event(), asyncio.Event()
        connect = router._connect_ws_until_ready

        async def delayed_connect(**kwargs):
            started.set()
            await release.wait()
            return await connect(**kwargs)

        monkeypatch.setattr(router, "_connect_ws_until_ready", delayed_connect)
        info = runtime.info
        await router._schedule_pre_reconnect(
            user_id=info.user_id, agent_type=info.agent_type, session_id="", instance_id=info.sandbox_id,
        )
        await asyncio.wait_for(started.wait(), timeout=5)
        owner = telemetry.start_request_trace("chat", "chat.send", channel="web", connection_id="c")
        with telemetry.bind_request_trace(owner):
            # The background leader can connect once this request yields to wait on it.
            asyncio.get_running_loop().call_soon(release.set)
            await router._get_ws_client(runtime)
        owner.finish("success")
        (_, headers), = handshakes
        assert headers["traceparent"].endswith("-00")
        wait, = (s for s in exporter.get_finished_spans() if s.name == "gw.agent.ws.wait")
        assert wait.parent.span_id == owner.span.get_span_context().span_id
        assert f"{wait.context.trace_id:032x}" == owner.trace_id
        assert owner.trace_id != headers["traceparent"].split("-")[1]
        assert not wait.links  # The unsampled reconnect has no exported target.


@pytest.mark.asyncio
@pytest.mark.parametrize("method,flags", [("chat.send", "01"), ("session.list", "00")])
async def test_adx_handshake_uses_connection_span_and_only_sampled_bit(tmp_path, monkeypatch, exporter, method, flags):
    """Inspect the final WSS headers after the transport creates its own span."""
    async with _network(tmp_path, monkeypatch) as (router, _, handshakes, _):
        request = telemetry.start_request_trace(
            "first", method, channel="web", connection_id="conn",
            trace_context={"traceparent": f"00-{TRACE_HEX}-{'b' * 16}-03", "tracestate": "vendor=first"},
        )
        try:
            with telemetry.bind_request_trace(request):
                client = await router._connect_ws_until_ready(instance_id="test-alice", agent_port=18092)
                await client.disconnect()
        finally:
            request.finish("success")

        (_, headers), = handshakes
        assert headers["authorization"] == "Bearer platform-secret"
        assert UUID(headers["x-trace-id"]).hex == TRACE_HEX
        _, trace_id, parent_id, sent_flags = headers["traceparent"].split("-")
        assert (trace_id, sent_flags) == (TRACE_HEX, flags)
        if flags == "00":
            assert not exporter.get_finished_spans()
        else:
            assert headers["tracestate"] == "vendor=first"
            span, = (s for s in exporter.get_finished_spans() if s.name == "gw.agent.ws.connect")
            assert parent_id == f"{span.context.span_id:016x}"
            assert span.parent.span_id == request.span.get_span_context().span_id


@pytest.mark.asyncio
async def test_adx_handshake_keeps_opaque_business_id_when_tracing_is_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "_runtime", None)
    async with _network(tmp_path, monkeypatch) as (router, _, handshakes, _):
        client = await router._connect_ws_until_ready(
            instance_id="test-alice", agent_port=18092, trace_id="business-id",
        )
        await client.disconnect()
        (_, headers), = handshakes
        assert headers["x-trace-id"] == "business-id"
        assert "traceparent" not in headers


@pytest.mark.asyncio
async def test_reconnect_does_not_reuse_background_parent_with_telemetry_off(tmp_path, monkeypatch):
    """A user can reconnect a stale socket before the router evicts it."""
    monkeypatch.setattr(telemetry, "_runtime", None)
    async with _network(tmp_path, monkeypatch) as (router, messages, handshakes, _):
        with telemetry.unsampled_background_trace("gw.agent.ws.pre_reconnect"):
            client = await router._connect_ws_until_ready(instance_id="test-alice", agent_port=18092)
        client.set_disconnect_handler(None)
        await client._ws.close()
        await asyncio.wait_for(client._receiver_task, timeout=3)
        try:
            assert (await client.send_request(_request(rid="user"), timeout=3)).ok
        finally:
            await client.disconnect()

        (_, background), (_, user) = handshakes
        assert user["authorization"] == background["authorization"] == "Bearer platform-secret"
        assert background["traceparent"].endswith("-00")
        assert user["x-trace-id"] != background["x-trace-id"]
        assert user["traceparent"].split("-")[1] == UUID(user["x-trace-id"]).hex
        assert user["traceparent"].endswith("-01")
        assert not messages[-1].get("traceparent")


@pytest.mark.asyncio
async def test_adx_reconnect_refreshes_handshake_without_changing_e2a_flags(tmp_path, monkeypatch, exporter):
    async with _network(tmp_path, monkeypatch) as (router, requests, handshakes, _):
        first = telemetry.start_request_trace(
            "first", "chat.send", channel="web", connection_id="conn",
            trace_context={"traceparent": TRACEPARENT, "tracestate": "vendor=first"},
        )
        with telemetry.bind_request_trace(first):
            client = await router._connect_ws_until_ready(instance_id="test-alice", agent_port=18092)
        first.finish("success")
        # Exercise the transport's on-demand reconnect, without router eviction.
        client.set_disconnect_handler(None)
        await client._ws.close()
        await asyncio.wait_for(client._receiver_task, timeout=3)
        second = telemetry.start_request_trace(
            "second", "chat.send", channel="web", connection_id="conn",
            trace_context={"traceparent": f"00-{'c' * 32}-{'a' * 16}-03"},
        )
        try:
            with telemetry.bind_request_trace(second):
                assert (await client.send_request(_request(rid="second"), timeout=3)).ok
        finally:
            second.finish("success")
            await client.disconnect()

        (_, original), (_, headers) = handshakes
        assert headers["authorization"] == original["authorization"] == "Bearer platform-secret"
        assert "tracestate" not in headers
        assert UUID(headers["x-trace-id"]).hex == second.trace_id != first.trace_id
        spans = [s for s in exporter.get_finished_spans() if s.context.trace_id == int(second.trace_id, 16)]
        connect, = (s for s in spans if s.name == "gw.agent.ws.connect")
        assert headers["traceparent"] == f"00-{second.trace_id}-{connect.context.span_id:016x}-01"
        delivery, = (s for s in spans if s.name == "gw.e2a.request")
        assert requests[0]["traceparent"] == f"00-{second.trace_id}-{delivery.context.span_id:016x}-03"


@pytest.mark.asyncio
async def test_adx_calls_own_a_client_span(monkeypatch, tmp_path, exporter):
    """Inside a request, ADX gets a parent that this side really recorded."""
    config = _config(monkeypatch)
    created = False
    requests = []

    def handle(request):
        nonlocal created
        requests.append(request)
        if request.method == "GET":
            rows = [{"id": "test-alice", "tenant_id": "appliance", "status": "running"}]
            return httpx.Response(200, json=rows if created else [])
        if request.method == "POST":
            created = True
            return httpx.Response(200, json={"environmentId": "test-alice"})
        return httpx.Response(200, json={"success": True})

    client = AdxControlClient(config, transport=httpx.MockTransport(handle))
    request = telemetry.start_request_trace(
        "req-1", "chat.send", channel="web", connection_id="conn")
    try:
        with telemetry.bind_request_trace(request):
            await client.create_sandbox(
                namespace="test", name="alice", workspace=str(tmp_path),
                runtime_spec={"rootfs": {"imageurl": "registry.example/agent:1"}},
            )
    finally:
        await client.close()
        request.finish("success")

    by_span_id = {format(span.context.span_id, "016x"): span
                  for span in exporter.get_finished_spans()}
    post = next(request for request in requests if request.method == "POST")
    parts = post.headers["traceparent"].split("-")

    assert parts[1] == format(request.span.get_span_context().trace_id, "032x")
    # The parent ADX receives must be a span this side actually recorded.
    client_span = by_span_id[parts[2]]
    assert client_span.name == "adx.control.request"
    assert client_span.parent.span_id == request.span.get_span_context().span_id
    # Creation preflight and readiness use the same GET but only the latter is aggregated.
    query = requests[0]
    query_span = by_span_id[query.headers["traceparent"].split("-")[2]]
    assert query_span.attributes["adx.request_id"] == query.headers["x-request-id"]
    assert [by_span_id[r.headers["traceparent"].split("-")[2]].name for r in requests] == [
        "adx.control.request", "adx.control.request", "adx.environment.wait",
    ]


@pytest.mark.parametrize("method,flags", [("chat.send", "01"), ("session.list", "00")])
async def test_instance_lookup_after_writer_stops(monkeypatch, exporter, method, flags):
    response = httpx.Response(200, json=[{"id": "test-alice", "tenant_id": "appliance"}])
    client = AdxControlClient(_config(monkeypatch), transport=httpx.MockTransport(lambda _: response))
    owner = telemetry.start_request_trace("r", method, channel="web", connection_id="c")
    try:
        with telemetry.bind_request_trace(owner):
            owner.finish("incomplete", reason="writer_stopped")
            await client.get_agent_info("test-alice")
    finally:
        await client.close()

    _, trace_id, parent_id, sampled = response.request.headers["traceparent"].split("-")
    assert (trace_id, sampled) == (owner.trace_id, flags)
    if flags == "01":
        query, = (s for s in exporter.get_finished_spans() if s.name == "adx.control.request")
        assert parent_id == f"{query.context.span_id:016x}"
    else:
        assert not exporter.get_finished_spans()


@pytest.mark.parametrize("method,explicit", [("chat.send", None), (None, None), (None, TRACE_HEX)])
async def test_wait_reuses_one_real_parent_for_all_polls(monkeypatch, exporter, method, explicit):
    config = _config(monkeypatch)
    probes = replace(config.router.probes, wait_running_interval_seconds=0.001)
    config = replace(config, router=replace(config.router, probes=probes))
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "GET" and request.url.path == "/api/instances"
        assert request.url.params["instance_id"] == "test-alice"
        status = "creating" if len(requests) < 4 else "running"
        return httpx.Response(200, json=[{"id": "test-alice", "tenant_id": config.tenant, "status": status}])

    client = AdxControlClient(config, transport=httpx.MockTransport(handle))
    parent = telemetry.start_request_trace("r", method, channel="web", connection_id="c") if method else None
    try:
        with telemetry.bind_request_trace(parent):
            result = await client.wait_until_running("test-alice", trace_id=explicit)
            assert telemetry.current_request_trace() is parent
    finally:
        await client.close()
        if parent:
            parent.finish("success")

    assert result["status"] == "running" and len(requests) == 4
    spans = [s for s in exporter.get_finished_spans() if s.name.startswith("adx.")]
    assert [s.name for s in spans] == ["adx.environment.wait"]
    wait = spans[0]
    assert wait.attributes["adx.poll.count"] == 4
    assert wait.attributes["adx.poll.interval_ms"] == 1
    assert wait.attributes["adx.final.status"] == "running"
    assert wait.attributes["gateway.outcome"] == "success"
    if parent:
        assert wait.parent.span_id == parent.span.get_span_context().span_id
        assert wait.context.trace_id == parent.span.get_span_context().trace_id
    elif explicit:
        assert wait.context.trace_id == int(explicit, 16)
    for request in requests:
        assert request.headers["traceparent"] == f"00-{wait.context.trace_id:032x}-{wait.context.span_id:016x}-01"
        assert UUID(request.headers["x-trace-id"]).int == wait.context.trace_id


@pytest.mark.parametrize("explicit", [None, TRACE_HEX])
async def test_control_wait_stays_unsampled(monkeypatch, exporter, explicit):
    requests = []

    def handle(request):
        requests.append(request)
        return httpx.Response(200, json=[{"id": "test-alice", "tenant_id": "appliance", "status": "running"}])

    client = AdxControlClient(_config(monkeypatch), transport=httpx.MockTransport(handle))
    parent = telemetry.start_request_trace("r", "session.list", channel="web", connection_id="c")
    try:
        with telemetry.bind_request_trace(parent):
            await client.wait_until_running("test-alice", trace_id=explicit)
    finally:
        await client.close()
        parent.finish("success")
    assert len(requests) == 1 and not exporter.get_finished_spans()
    _, trace_id, _, flags = requests[0].headers["traceparent"].split("-")
    assert trace_id == (explicit or parent.trace_id) and flags == "00"
    assert UUID(requests[0].headers["x-trace-id"]).hex == trace_id


@pytest.mark.parametrize("failure,expected,outcome", [
    ("terminal", AdxControlError, "failed"), ("http", AdxControlError, "failed"),
    ("timeout", AdxCreateTimeout, "timeout"), ("cancelled", asyncio.CancelledError, "cancelled"),
])
async def test_wait_finishes_on_early_exit(monkeypatch, exporter, failure, expected, outcome):
    async def handle(request):
        if failure == "timeout":
            await asyncio.Event().wait()
        if failure == "cancelled":
            raise asyncio.CancelledError
        if failure == "http":
            return httpx.Response(503, json={"message": "private error"})
        return httpx.Response(200, json=[{"id": "test-alice", "tenant_id": "appliance", "status": "failed"}])

    config = replace(_config(monkeypatch), connect_timeout_seconds=0.05)
    client = AdxControlClient(config, transport=httpx.MockTransport(handle))
    try:
        with pytest.raises(expected):
            await client.wait_until_running("test-alice")
    finally:
        await client.close()
    assert telemetry.current_request_trace() is None
    wait, = exporter.get_finished_spans()
    assert wait.name == "adx.environment.wait" and wait.attributes["adx.poll.count"] == 1
    assert wait.attributes["gateway.outcome"] == outcome
    assert wait.attributes["gateway.reason"] == ("cancelled" if failure == "cancelled" else expected.__name__)
    if failure == "http":
        assert wait.attributes["http.response.status_code"] == 503
        assert "private error" not in str(wait.attributes)
    elif failure == "terminal":
        assert wait.attributes["adx.final.status"] == "failed"


async def test_missing_replacement_is_a_visibility_timeout(monkeypatch, exporter):
    config = replace(_config(monkeypatch), connect_timeout_seconds=0.05)
    client = AdxControlClient(config, transport=httpx.MockTransport(lambda _: httpx.Response(404)))
    try:
        with pytest.raises(AgentNotVisibleError) as exc:
            await client.wait_until_running("test-alice", expected_generation="ours")
        assert isinstance(exc.value.__cause__, TimeoutError)
    finally:
        await client.close()
    wait, = exporter.get_finished_spans()
    assert wait.attributes["gateway.outcome"] == "timeout"
    assert wait.attributes["gateway.reason"] == "AgentNotVisibleError"
    assert wait.attributes["adx.final.status"] == "not_found"
    assert wait.attributes["http.response.status_code"] == 404


async def test_concurrent_polling_keeps_generation_checks_and_standalone_get(monkeypatch, exporter):
    config = _config(monkeypatch)
    probes = replace(config.router.probes, wait_running_interval_seconds=0.001)
    config = replace(config, router=replace(config.router, probes=probes))
    headers = {"a": [], "b": [], "standalone": [], "invoke": []}
    first_poll = asyncio.Event()
    release = asyncio.Event()

    async def handle(request):
        if request.method == "POST":
            assert request.url.path == "/direct/a/invoke"
            headers["invoke"].append(request.headers["traceparent"])
            return httpx.Response(200, json={"exit_code": 0, "stdout": "ours"})
        key = request.url.params["instance_id"]
        headers[key].append(request.headers["traceparent"])
        if key == "a" and len(headers[key]) == 1:
            first_poll.set()
            await release.wait()
            return httpx.Response(404)
        return httpx.Response(200, json=[{"id": key, "tenant_id": config.tenant, "status": "running"}])

    client = AdxControlClient(config, transport=httpx.MockTransport(handle))
    task = asyncio.create_task(client.wait_until_running("a", expected_generation="ours"))
    try:
        await asyncio.wait_for(first_poll.wait(), 1)
        await client.wait_until_running("b")
        await client.get_agent_info("standalone")
        release.set()
        assert (await task)["status"] == "running"
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await client.close()
    spans = {s.context.span_id: s for s in exporter.get_finished_spans()}
    assert len(spans) == 4
    assert len(headers["a"]) == 2 and headers["a"][0] == headers["a"][1]
    assert all(len(headers[key]) == 1 for key in ("b", "standalone", "invoke"))
    owners = {key: spans[int(values[0].split("-")[2], 16)] for key, values in headers.items()}
    assert owners["a"].name == owners["b"].name == "adx.environment.wait"
    assert owners["a"].context.trace_id != owners["b"].context.trace_id
    assert owners["a"].attributes["adx.poll.count"] == 2
    assert owners["b"].attributes["adx.poll.count"] == 1
    assert owners["a"].attributes["http.response.status_code"] == 200
    assert owners["standalone"].name == "adx.control.request"
    assert owners["invoke"].name == "adx.control.invoke"
    assert owners["invoke"].parent.span_id == owners["a"].context.span_id
    for key, owner in owners.items():
        assert headers[key][0].split("-")[1] == format(owner.context.trace_id, "032x")


async def test_disabled_wait_preserves_get_and_opaque_business_id(monkeypatch):
    monkeypatch.setattr(telemetry, "_runtime", None)
    monkeypatch.setenv("OTEL_ENABLED", "false")
    runtime = telemetry.configure_gateway_telemetry({"telemetry": {"enabled": True}})
    calls = []

    def handle(request):
        calls.append(request)
        return httpx.Response(200, json=[{"id": "test-alice", "tenant_id": "appliance", "status": "running"}])

    client = AdxControlClient(_config(monkeypatch), transport=httpx.MockTransport(handle))
    try:
        result = await client.wait_until_running("test-alice", trace_id="legacy-trace")
    finally:
        await client.close()
    assert runtime.tracer is None and result["status"] == "running"
    request, = calls
    assert request.method == "GET" and request.headers["x-trace-id"] == "legacy-trace"
    assert "x-request-id" not in request.headers
    assert "traceparent" not in request.headers


CALLER_TRACE_HEX = "6a945399111141118111111111111111"
UPSTREAM_SPAN_HEX = "b" * 16


@pytest.fixture(autouse=True)
async def _isolate_gateway_telemetry():
    await telemetry.shutdown_gateway_telemetry()
    yield
    await telemetry.shutdown_gateway_telemetry()


@pytest.mark.asyncio
async def test_warmup_traceparent_reaches_adx_create(monkeypatch):
    monkeypatch.setattr(telemetry, "_runtime", None)
    runtime = telemetry.configure_gateway_telemetry(
        {"telemetry": {"enabled": True, "exporter": "none"}},
    )
    exporter = InMemorySpanExporter()
    runtime.provider.add_span_processor(SimpleSpanProcessor(exporter))
    router, _ = _router(_config(monkeypatch))
    await router.connect("")
    try:
        await router._warmup_user_agent("alice", trace_context={
            "traceparent": f"00-{CALLER_TRACE_HEX}-{UPSTREAM_SPAN_HEX}-01",
        })
        pending = list(getattr(router, "_background_tasks", ()))
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

        spans = {span.name: span for span in exporter.get_finished_spans()}
        warmup = spans["gw.connect.warmup"]
        create = spans["gw.agent.create"]
        post = next(r for r in router.test_api.requests if r.method == "POST")
        parts = post.headers["traceparent"].split("-")

        assert warmup.context.trace_id == int(CALLER_TRACE_HEX, 16)
        assert warmup.parent.span_id == int(UPSTREAM_SPAN_HEX, 16)
        assert create.context.trace_id == int(CALLER_TRACE_HEX, 16)
        assert create.parent.span_id == warmup.context.span_id
        assert parts[1] == CALLER_TRACE_HEX
        # The ADX call now owns its own client span under the create operation,
        # so the parent ADX receives is a span that really exists on this side.
        # Several ADX calls share the name; match the one the POST actually used.
        by_span_id = {format(span.context.span_id, "016x"): span
                      for span in exporter.get_finished_spans()}
        client = by_span_id[parts[2]]
        assert client.name == "adx.control.request"
        assert client.context.trace_id == int(CALLER_TRACE_HEX, 16)
        assert client.parent.span_id == create.context.span_id
    finally:
        await router.shutdown()


@pytest.mark.asyncio
async def test_file_request_span_covers_connect_and_not_transfer(exporter):
    """File export span owns the ADX parent and ends before the caller consumes."""
    from agent_gateway.extensions.adx.file_transport import file_request

    sent = []
    closed = []

    class FakeResponse:
        status_code = 200

        async def aiter_bytes(self, chunk_size=4096):
            yield b"chunk"

    class FakeStream:
        async def __aenter__(self):
            await asyncio.sleep(0.05)
            return FakeResponse()

        async def __aexit__(self, exc_type, exc, tb):
            closed.append(exc_type)
            return False

    class FakeHttp:
        def stream(self, method, url, params=None, headers=None, content=None):
            sent.append(headers)
            return FakeStream()

    class FakeConfig:
        ingress_url = "https://adx.example"
        token = "tok"

    class FakeControl:
        config = FakeConfig()
        http = FakeHttp()

    request = telemetry.start_request_trace("req-file", "chat.send", channel="web", connection_id="conn")
    try:
        with telemetry.bind_request_trace(request):
            async with file_request(FakeControl(), "env1", "GET", "/big.bin") as response:
                with telemetry.trace_operation("caller.work") as caller:
                    assert caller is not None
                    assert await response.aiter_bytes().__anext__() == b"chunk"
    finally:
        request.finish("success")

    spans = {span.name: span for span in exporter.get_finished_spans()}
    file_span = spans["adx.file.request"]
    assert file_span.attributes["adx.environment"] == masked_with_fp("env1")
    caller_span = spans["caller.work"]
    root = request.span.get_span_context()

    traceparent = sent[0]["traceparent"].split("-")
    assert traceparent[1] == format(root.trace_id, "032x")
    assert int(traceparent[2], 16) == file_span.context.span_id
    assert file_span.parent.span_id == root.span_id
    # The transfer belongs to the caller: its span hangs under the request, not the file span.
    assert caller_span.parent.span_id == root.span_id
    # The span ends before the caller starts consuming the response.
    assert file_span.end_time <= caller_span.start_time
    # It still covers connection setup.
    assert (file_span.end_time - file_span.start_time) >= 0.03 * 1e9
    assert closed == [None]
