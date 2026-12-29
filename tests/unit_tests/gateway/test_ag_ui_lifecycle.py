# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Exercise ownership at the ASGI boundary, including interrupted writes."""

import asyncio
import json
import threading

import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.protocol.ag_ui.http import AGUIConfig, RUN_PATH, attach_ag_ui_routes
from agent_gateway.channel_manager.protocol.ag_ui.store import SqliteThreadStore, ThreadKey, ThreadStore
from tests.unit_tests.gateway.test_ag_ui import (
    Channel, Host, body, business_bus, client, decode, user,
)

KEY = ThreadKey("alice", "thread")


def gateway(store, host):
    app = FastAPI()
    attach_ag_ui_routes(app, Channel(), store=store, backend=host)
    return app


@pytest.mark.parametrize("mode", ["tools", "text", "direct", "drop"])
async def test_successor_can_start_during_terminal_send(tmp_path, business_bus, mode):
    from agent_gateway.extensions_v2.business_models import DirectResponse, Dropped

    if mode in {"direct", "drop"}:
        async def shortcut(event, ops, next_handler):
            return Dropped("ignored") if mode == "drop" else DirectResponse("local")

        business_bus.register_event_handler("gateway.message_normalize", shortcut, {})

    path = tmp_path / "threads.db"
    first, second = SqliteThreadStore(path), SqliteThreadStore(path)
    host = Host()
    host.behavior = mode
    app = gateway(first, host)
    successor = None

    async def pause_at_finish(scope, receive, send):
        async def intercept(message):
            nonlocal successor
            await send(message)
            if b"RUN_FINISHED" not in message.get("body", b""):
                return
            # The ASGI send has delivered the final frame, but Gateway A has not
            # returned to its response generator to run the finally block.
            snapshot, active = await second.load(KEY)
            assert active is None
            assert len(snapshot["messages"]) == (1 if mode == "drop" else 2)
            if mode == "tools":
                assert [call["id"] for call in snapshot["pending"]] == ["call1", "call2"]
            successor = await second.claim(KEY, "r2")

        await app(scope, receive, intercept)

    tools = [{"name": "set_value", "description": "Set value", "parameters": {"type": "object"}}]
    async with client(pause_at_finish) as http:
        events = decode(await http.post(RUN_PATH, json=body(tools=tools)))
    assert events[-1]["type"] == "RUN_FINISHED"
    assert successor is not None
    assert await first.load(KEY) == (successor.snapshot, successor.request_id)
    assert not host.cancelled


@pytest.mark.parametrize("commit", [False, True])
async def test_uncertain_terminal_write_reads_back_without_retry_or_cancel(tmp_path, monkeypatch, commit):
    store = SqliteThreadStore(tmp_path / "threads.db")
    host = Host()
    save = store.save
    releases = 0

    async def interrupted(claim, snapshot, *, release=False):
        nonlocal releases
        if not release:
            return await save(claim, snapshot)
        releases += 1
        if commit:
            await save(claim, snapshot, release=True)
        raise OSError("private connection details")

    monkeypatch.setattr(store, "save", interrupted)
    async with client(gateway(store, host)) as http:
        response = await http.post(RUN_PATH, json=body())
        events = decode(response)
        retry = await http.post(RUN_PATH, json=body())
    assert releases == 1 and not host.cancelled
    assert len(host.inputs) == 1
    assert "private connection details" not in response.text
    assert retry.status_code == 409
    if commit:
        assert events[-1]["type"] == "RUN_FINISHED"
        assert retry.json()["code"] == "DUPLICATE_RUN"
    else:
        assert events[-1]["type"] == "RUN_ERROR"
        assert events[-1]["code"] == "STORE_UNAVAILABLE"
        assert not any(e["type"] == "RUN_FINISHED" for e in events)
        assert retry.json()["code"] == "THREAD_BUSY"


async def test_db_failure_before_stream_does_not_dispatch_or_fall_back(tmp_path, monkeypatch):
    store = SqliteThreadStore(tmp_path / "threads.db")
    host = Host()

    async def unavailable(key, run_id):
        raise OSError("private connection details")

    monkeypatch.setattr(store, "claim", unavailable)
    async with client(gateway(store, host)) as http:
        response = await http.post(RUN_PATH, json=body())
    assert (response.status_code, response.json()["code"]) == (503, "STORE_UNAVAILABLE")
    assert "private connection details" not in response.text
    assert not host.creates and not host.inputs
    assert not (tmp_path / "threads.db").exists()


async def test_cancellation_during_claim_releases_only_after_commit(tmp_path, monkeypatch):
    store = SqliteThreadStore(tmp_path / "threads.db")
    host = Host()
    claim = store.claim
    acquired, resume = asyncio.Event(), asyncio.Event()

    async def delayed(key, run_id):
        result = await claim(key, run_id)
        acquired.set()
        await resume.wait()
        return result

    monkeypatch.setattr(store, "claim", delayed)
    async with client(gateway(store, host)) as http:
        request = asyncio.create_task(http.post(RUN_PATH, json=body()))
        await asyncio.wait_for(acquired.wait(), 5)
        request.cancel()
        await asyncio.sleep(0)
        resume.set()
        with pytest.raises(asyncio.CancelledError):
            await request
    snapshot, active = await store.load(KEY)
    assert active is None and not snapshot["messages"] and not host.creates


async def test_tool_approval_can_resume_before_gateway_cleanup(tmp_path):
    path = tmp_path / "threads.db"
    host = Host()
    host.behavior = "tools"
    first = gateway(SqliteThreadStore(path), host)
    store = SqliteThreadStore(path)
    second = gateway(store, host)
    tools = [{"name": "set_value", "description": "Set value", "parameters": {"type": "object"}}]

    async def overlap(scope, receive, send):
        async def intercept(message):
            await send(message)
            if b"RUN_FINISHED" in message.get("body", b""):
                snapshot, _ = await store.load(KEY)
                history = [user(), {"role": "assistant", "id": snapshot["messages"][-1]["id"]}]
                answers = [{"id": f"t{i}", "role": "tool", "toolCallId": f"call{i}", "content": "ok"}
                           for i in (1, 2)]
                host.behavior = "text"
                async with client(second) as http:
                    result = await http.post(RUN_PATH, json=body(history + answers, "r2", state={}))
                assert decode(result)[-1]["type"] == "RUN_FINISHED"

        await first(scope, receive, intercept)

    async with client(overlap) as http:
        result = await http.post(RUN_PATH, json=body(tools=tools, state={}))
        assert decode(result)[-1]["type"] == "RUN_FINISHED"
    final, active = await store.load(KEY)
    assert not final["pending"] and active is None
    assert len(final["messages"]) == 5
    assert len(host.creates) == 1 and len(host.inputs) == 2
    assert host.inputs[0][1] == host.inputs[1][1] == final["session_id"]


async def test_timeout_does_not_abandon_a_running_sqlite_transaction(tmp_path, monkeypatch):
    store = ThreadStore(tmp_path / "threads.db")
    original = store.claim
    started, resume = threading.Event(), threading.Event()

    def slow_claim(*args):
        started.set()
        assert resume.wait(timeout=5)
        return original(*args)

    monkeypatch.setattr(store, "claim", slow_claim)
    app = FastAPI()
    attach_ag_ui_routes(app, Channel(), store=store, backend=Host(), config=AGUIConfig(store_timeout=0.1))
    async with client(app) as http:
        task = asyncio.create_task(http.post(RUN_PATH, json=body()))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            await asyncio.sleep(0.15)
            assert not task.done()
        finally:
            resume.set()
        assert decode(await task)[-1]["type"] == "RUN_FINISHED"
    assert store.load("alice", "thread")[1] is None


async def test_repeated_cancellation_waits_for_sqlite_worker_before_releasing(tmp_path, monkeypatch):
    store, host = ThreadStore(tmp_path / "threads.db"), Host()
    started, resume, committed = threading.Event(), threading.Event(), threading.Event()
    claim = store.claim

    def slow_claim(*args):
        started.set()
        assert resume.wait(5)
        result = claim(*args)
        committed.set()
        return result

    monkeypatch.setattr(store, "claim", slow_claim)
    async with client(gateway(store, host)) as http:
        task = asyncio.create_task(http.post(RUN_PATH, json=body()))
        try:
            assert await asyncio.to_thread(started.wait, 3)
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.sleep(0)
        finally:
            resume.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert await asyncio.to_thread(committed.wait, 3)
        assert not host.creates and not host.inputs
        assert store.load("alice", "thread")[1] is None
        assert decode(await http.post(RUN_PATH, json=body(run_id="next")))[-1]["type"] == "RUN_FINISHED"


async def test_raw_asgi_cancellation_during_terminal_commit(tmp_path, monkeypatch):
    store, host = SqliteThreadStore(tmp_path / "threads.db"), Host()
    started, resume = asyncio.Event(), asyncio.Event()
    save = store.save

    async def delayed(claim, snapshot, *, release=False):
        if release:
            started.set()
            await resume.wait()
        await save(claim, snapshot, release=release)

    monkeypatch.setattr(store, "save", delayed)
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
             "http_version": "1.1", "scheme": "http", "method": "POST", "path": RUN_PATH,
             "query_string": b"", "headers": [(b"authorization", b"Bearer alice")]}
    sent = []

    async def receive():
        return {"type": "http.request", "body": json.dumps(body()).encode()}

    async def send(message):
        sent.append(message.get("body", b""))

    request = asyncio.create_task(gateway(store, host)(scope, receive, send))
    await asyncio.wait_for(started.wait(), timeout=5)
    request.cancel()
    await asyncio.sleep(0)
    resume.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    snapshot, active = await store.load(KEY)
    assert active is None and len(snapshot["messages"]) == 2
    assert not host.cancelled and b"RUN_FINISHED" not in b"".join(sent)
