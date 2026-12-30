# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""AG-UI SQL contract, also exercised against dedicated enterprise databases."""

import asyncio
import json
import sqlite3
from contextlib import AsyncExitStack, asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import anyio
import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.provider_domains import PROVIDER_DOMAIN_SESSION_METADATA
from fastapi import FastAPI

pytest.importorskip("openjiuwen_runtime.foundation.db")
from openjiuwen_runtime.foundation.db import SQLiteHandler, sqlalchemy_handler
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import DeclarativeBase

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.protocol.ag_ui.db_store import DbThreadStore
from agent_gateway.channel_manager.protocol.ag_ui.http import AGUIConfig, RUN_PATH, attach_ag_ui_routes
from agent_gateway.channel_manager.protocol.ag_ui.store import AGUIError, ClaimLostError, ThreadKey
from agent_gateway.channel_manager.web.web_connect import WebChannel, WebChannelConfig
from agent_gateway.common import external_providers, model_selection_store
from agent_gateway.config.enterprise.tables import ALL_TABLE_DEFINITIONS
from agent_gateway.config.enterprise.tables.ag_ui_models import AG_UI_TABLE_DEFINITIONS
from agent_gateway.extensions.runtime_management_extension.runtime_routed_client import RuntimeRoutedAgentClient
from agent_gateway.message_handler import MessageHandler
from agent_gateway.routing import session_metadata_remote
from agent_gateway.southbound.control.runtime import RouteResult
from agent_gateway.storage.errors import StorageUnavailableError
from tests.unit_tests.gateway.test_ag_ui import Channel, Host, body, client, decode, user
from tests.unit_tests.gateway.test_ag_ui_identity import sources


@asynccontextmanager
async def connected_handlers(factory, monkeypatch):
    """Use two pools and independent ORM registries, as in two Gateway processes."""
    async with AsyncExitStack() as stack:
        handlers = [factory(), factory()]
        for handler in handlers:
            class LocalBase(DeclarativeBase):
                pass

            stack.callback(LocalBase.registry.dispose)
            await handler.connect()
            stack.push_async_callback(handler.disconnect)
            with monkeypatch.context() as patch:
                patch.setattr(sqlalchemy_handler, "Base", LocalBase)
                for definition in AG_UI_TABLE_DEFINITIONS:
                    assert definition in ALL_TABLE_DEFINITIONS
                    await handler.init_table(definition)
            await DbThreadStore(handler).check_ready()
        yield handlers


async def assert_conflict(store, key, run_id, code):
    with pytest.raises(AGUIError) as error:
        await store.claim(key, run_id)
    assert (error.value.status, error.value.code) == (409, code)


class RuntimePod(Host):
    """Adapt the existing tool host to the delegated router's HTTP boundary."""

    def __init__(self):
        super().__init__()
        self.envelopes = []

    async def send_request(self, env, *, base_url, timeout=None):
        self.envelopes.append(env)
        if env.method == "session.create":
            payload = {"session_id": await self.create(env.user_id, env.params["create_token"])}
        elif env.method == "history.get":
            payload = {"messages": await self.history(env.user_id, env.session_id), "total_pages": 1}
        else:
            assert env.method == "session.get_metadata"
            payload = {}
        return AgentResponse(env.request_id, env.channel, payload=payload)

    async def send_request_stream(self, env, *, base_url):
        self.envelopes.append(env)
        async for payload in self.stream(env.user_id, env.session_id, env.request_id, env.params):
            yield AgentResponseChunk(env.request_id, env.channel, payload=payload)


class DbStoreContract:
    # Keep the fixture visible to both the SQLite and integration subclasses.
    enterprise_sources = staticmethod(sources)

    @pytest.fixture
    def key(self):
        return ThreadKey("alice", uuid4().hex)

    @pytest.fixture
    def stores(self, handlers):
        return tuple(DbThreadStore(handler) for handler in handlers)

    @pytest.mark.parametrize("existing", [False, True])
    async def test_only_one_claim_wins(self, stores, key, existing):
        if existing:
            seed = await stores[0].claim(key, "seed")
            await stores[0].save(seed, seed.snapshot, release=True)
        barrier = asyncio.Barrier(10)

        async def attempt(index):
            await barrier.wait()
            return await stores[index % 2].claim(key, str(index))

        results = await asyncio.gather(*(attempt(i) for i in range(10)), return_exceptions=True)
        winners = [i for i, result in enumerate(results) if not isinstance(result, BaseException)]
        assert len(winners) == 1, results
        index = winners[0]
        winner = results[index]
        for i, result in enumerate(results):
            if i != index:
                assert isinstance(result, AGUIError), result
                assert (result.status, result.code) == (409, "THREAD_BUSY")
        other = stores[1 - index % 2]
        await assert_conflict(other, key, str(index), "THREAD_BUSY")
        await stores[index % 2].save(winner, winner.snapshot, release=True)
        await assert_conflict(other, key, str(index), "DUPLICATE_RUN")
        retry = await other.claim(key, str((index + 1) % 10))
        assert retry.snapshot["create_token"] == winner.snapshot["create_token"]
        assert retry.request_id != winner.request_id

    @pytest.mark.parametrize("superseded", [False, True])
    async def test_lost_claim_commit_reply_requires_current_ownership(self, stores, key, monkeypatch, superseded):
        first, second = stores
        write = first._write

        async def lose_reply(operation):
            owner = await write(operation)
            if superseded:
                await second.save(owner, owner.snapshot, release=True)
                await second.claim(key, "next")
            raise ConnectionError("lost commit reply")

        monkeypatch.setattr(first, "_write", lose_reply)
        if superseded:
            with pytest.raises(ConnectionError, match="lost commit reply"):
                await first.claim(key, "run")
            await assert_conflict(second, key, "other", "THREAD_BUSY")
        else:
            owner = await first.claim(key, "run")
            assert await second.load(key) == (owner.snapshot, owner.request_id)
            await second.save(owner, owner.snapshot, release=True)
            await assert_conflict(second, key, "run", "DUPLICATE_RUN")

    async def test_lost_commit_reply_and_failed_readback_keep_thread_busy(self, stores, key, monkeypatch):
        first, second = stores
        write = first._write
        committed = None
        readback = Mock(side_effect=ConnectionError("readback unavailable"))

        async def lose_reply(operation):
            nonlocal committed
            committed = await write(operation)
            monkeypatch.setattr(first._engine.sync_engine.pool, "connect", readback)
            raise ConnectionError("lost commit reply")

        monkeypatch.setattr(first, "_write", lose_reply)
        host, app = Host(), FastAPI()
        attach_ag_ui_routes(app, Channel(), backend=host, store=first)
        payload = body(threadId=key.thread_id, run_id="lost-reply")
        async with client(app) as http:
            reply = await http.post(RUN_PATH, json=payload)
        assert (reply.status_code, reply.json()["code"]) == (503, "STORE_UNAVAILABLE")
        readback.assert_called()
        assert not host.creates and not host.inputs and not host.cancelled
        assert committed is not None
        assert await second.load(key) == (committed.snapshot, committed.request_id)
        await assert_conflict(second, key, "retry", "THREAD_BUSY")
        # Only the test has the original token captured before losing the reply.
        await second.save(committed, committed.snapshot, release=True)
        await assert_conflict(second, key, payload["runId"], "DUPLICATE_RUN")

    async def test_claim_timeout_after_commit_preserves_pending_and_allows_retry(self, stores, key, monkeypatch):
        first, second = stores
        seed = await second.claim(key, "seed")
        seed.snapshot.update(session_id="sid", pending=[{"id": "call", "interrupt_id": "original"}])
        await second.save(seed, seed.snapshot, release=True)
        write = first._write
        committed = asyncio.Event()

        async def delay_first_reply(operation):
            if committed.is_set():
                return await write(operation)
            # Deliver the storage timeout at the missing reply, never during COMMIT.
            with anyio.move_on_after(3, shield=True) as guard:
                await write(operation)
                committed.set()
                guard.shield = False
                await anyio.sleep_forever()
            pytest.fail("claim did not commit and time out while waiting for its reply")

        monkeypatch.setattr(first, "_write", delay_first_reply)
        host, app = Host(), FastAPI()
        attach_ag_ui_routes(app, Channel(), backend=host, store=first, config=AGUIConfig(store_timeout=0.5))
        answer = {"role": "tool", "id": "result", "toolCallId": "call", "content": "yes"}
        async with client(app) as http:
            reply = await asyncio.wait_for(
                http.post(RUN_PATH, json=body([answer], "late", threadId=key.thread_id, state={})), 5,
            )
        assert committed.is_set()
        assert (reply.status_code, reply.json()["code"]) == (503, "STORE_UNAVAILABLE")
        assert not host.creates and not host.inputs and not host.cancelled
        assert await second.load(key) == (seed.snapshot, None)
        await assert_conflict(second, key, "late", "DUPLICATE_RUN")
        retry = await second.claim(key, "retry")
        assert retry.snapshot == seed.snapshot
        await second.save(retry, retry.snapshot, release=True)

    @pytest.mark.parametrize("state", ["rollback", "superseded", "unavailable"])
    async def test_cancelled_claim_requires_positive_proof_before_release(self, stores, key, monkeypatch, state):
        first, second = stores
        write = first._write
        current = None

        async def interrupted(operation):
            nonlocal current
            if state == "rollback":
                async with first._engine.begin() as conn:
                    await operation(conn)
                    raise asyncio.CancelledError()
            current = await write(operation)
            if state == "superseded":
                await second.save(current, current.snapshot, release=True)
                current = await second.claim(key, "next")
            else:
                monkeypatch.setattr(first._engine.sync_engine.pool, "connect", unavailable)
            raise asyncio.CancelledError()

        def unavailable():
            raise OSError("database unreachable")

        monkeypatch.setattr(first, "_write", interrupted)
        with pytest.raises(asyncio.CancelledError):
            await first.claim(key, "run")
        if current is None:
            retry = await second.claim(key, "run")
            await second.save(retry, retry.snapshot, release=True)
        else:
            assert await second.load(key) == (current.snapshot, current.request_id)
            await second.save(current, current.snapshot, release=True)

    async def test_stale_owner_and_blocked_history(self, stores, key):
        first, second = stores
        old = await first.claim(key, "old")
        state = {**old.snapshot, "session_id": "original"}
        await first.save(old, state)
        await first.save(old, state)  # unchanged content must not look like lost ownership
        assert await second.load(key) == (state, old.request_id)
        await first.save(old, state, release=True)
        current = await second.claim(key, "next")
        for release in (False, True):
            with pytest.raises(ClaimLostError):
                await first.save(old, old.snapshot, release=release)
        assert await first.load(key) == (state, current.request_id)
        await second.save(current, {**state, "blocked": True}, release=True)
        await assert_conflict(first, key, "next", "HISTORY_INCOMPLETE")

    async def test_claim_rolls_back_after_run_insert(self, handlers, stores, key):
        first, second = stores
        seed = await first.claim(key, "seed")
        await first.save(seed, seed.snapshot, release=True)

        def interrupt(conn, cursor, statement, parameters, context, executemany):
            if context.isinsert and context.compiled.statement.table.name == "ag_ui_runs":
                raise RuntimeError("injected after run insert")

        engine = handlers[0].get_engine().sync_engine
        event.listen(engine, "after_cursor_execute", interrupt)
        try:
            with pytest.raises(RuntimeError, match="injected after run insert"):
                await first.claim(key, "retry")
        finally:
            event.remove(engine, "after_cursor_execute", interrupt)
        assert await second.load(key) == (seed.snapshot, None)
        retry = await second.claim(key, "retry")
        assert retry.snapshot == seed.snapshot

    async def test_exact_identity_and_large_snapshot(self, stores, key):
        first, second = stores
        name = key.thread_id + "审批" * 1024
        original = ThreadKey("alice", name)
        run_id = "R" * 2048
        owner = await first.claim(original, run_id)
        for other in (ThreadKey("Alice", name), ThreadKey("alice", name + " ")):
            with pytest.raises(AGUIError) as error:
                await second.load(other)
            assert (error.value.status, error.value.code) == (404, "THREAD_NOT_FOUND")
            independent = await second.claim(other, run_id)
            assert independent.snapshot["create_token"] != owner.snapshot["create_token"]
        refs = [{"role": "user", "id": str(i), "request_id": owner.request_id} for i in range(1100)]
        snapshot = {**owner.snapshot, "messages": refs}
        await first.save(owner, snapshot, release=True)
        for distinct in (run_id.lower(), run_id + " "):
            claim = await second.claim(original, distinct)
            assert claim.snapshot == snapshot
            await second.save(claim, snapshot, release=True)
        await assert_conflict(first, original, run_id, "DUPLICATE_RUN")

    async def test_client_tools_resume_on_another_gateway(self, stores, key):
        host = Host()

        def connect(store):
            gateway = FastAPI()
            attach_ag_ui_routes(gateway, Channel(), backend=host, store=store)
            return client(gateway)

        await self._resume_tools(stores, key, host, connect)

    async def test_enterprise_tool_resume_through_runtime(self, stores, key, enterprise_sources, monkeypatch):
        pod = RuntimePod()
        manager = AsyncMock()
        manager.route.return_value = RouteResult("http://pod/sse", "pod", "route")
        monkeypatch.setenv("JIUWENSWARM_LINK_MTLS_MODE", "off")
        monkeypatch.setitem(
            external_providers._providers, PROVIDER_DOMAIN_SESSION_METADATA,
            session_metadata_remote.SessionMetadataRemoteProvider(),
        )
        monkeypatch.setattr(model_selection_store, "get_session_model_selection", lambda sid: None)
        gateways = {}
        async with AsyncExitStack() as stack:
            for store in stores:
                router = RuntimeRoutedAgentClient(route_client=manager, http_client=pod, touch_interval_seconds=0)
                await router.connect("")
                stack.push_async_callback(router.disconnect)
                handler = object.__new__(MessageHandler)
                handler.agent_client = router
                handler._session_login_bindings = SimpleNamespace(lookup=AsyncMock(return_value=None))
                channel = WebChannel(WebChannelConfig(enabled=True), RobotMessageRouter())
                channel.ag_ui_agent_client = router
                channel.ag_ui_message_handler = handler
                app = FastAPI()
                attach_ag_ui_routes(app, channel, store=store)
                gateways[store] = (app, router)

            def connect(store):
                app, router = gateways[store]
                # The provider binding is process-global. Each request uses its gateway's client.
                monkeypatch.setattr(session_metadata_remote, "_agent_client", router)
                http = client(app, "initial-token" if store is stores[0] else "refreshed-token")
                http.headers.update({"X-Group-Id": "org", "X-Bot-Id": "bot"})
                return http

            scoped = ThreadKey('["ag-ui:v1","org","bot","user"]', key.thread_id)
            await self._resume_tools(stores, scoped, pod, connect)

        assert enterprise_sources.user_session.await_args_list == [
            call("Bearer initial-token"), call("Bearer refreshed-token"),
            call("Bearer refreshed-token"), call("Bearer initial-token"),
        ]
        assert enterprise_sources.active_grants.await_count == 4
        assert enterprise_sources.get.await_args_list == [call(resource_id="bot")] * (4 + len(pod.envelopes))
        assert [env.method for env in pod.envelopes] == [
            "session.create", "session.get_metadata", "chat.send",
            "history.get", "session.get_metadata", "chat.send",
            "history.get", "session.get_metadata", "chat.send",
        ]
        sid = pod.inputs[0][1]
        assert "-token" not in json.dumps(await stores[1].load(scoped))
        assert manager.rebind.await_count == 1
        assert manager.rebind.await_args.kwargs["to_session_id"] == sid
        for route, env in zip(manager.route.await_args_list, pod.envelopes, strict=True):
            assert route.kwargs == {
                "user_id": "user", "group_id": "org", "bot_id": "bot", "request_id": env.request_id,
                "session_id": "org:bot:user" if env.method == "session.create" else sid,
            }
            assert env.workspace_key and env.workspace_key == pod.envelopes[0].workspace_key
            assert "-token" not in json.dumps(env.to_dict())

    async def _resume_tools(self, stores, key, host, connect):
        host.behavior = "tools"
        tools = [{"name": "set_value", "description": "Set value", "parameters": {"type": "object"}}]

        async with connect(stores[0]) as http:
            response = await http.post(RUN_PATH, json=body(threadId=key.thread_id, tools=tools, state={}))
            events = decode(response)
        assert events[-1]["outcome"]["pendingToolCallIds"] == ["call1", "call2"]
        assistant = next(e["parentMessageId"] for e in events if e["type"] == "TOOL_CALL_START")
        snapshot, active = await stores[1].load(key)
        assert active is None
        assert snapshot["pending"] == [{"id": f"call{i}", "interrupt_id": f"interrupt{i}"} for i in (1, 2)]

        host.behavior = "text"
        calls = [{"id": f"call{i}", "type": "function", "function": {
            "name": "set_value", "arguments": json.dumps({"value": i}),
        }} for i in (1, 2)]
        history = [user(), {"id": assistant, "role": "assistant", "toolCalls": calls}]
        results = [{"id": f"result{i}", "role": "tool", "toolCallId": f"call{i}", "content": "ok"}
                   for i in (2, 1)]
        async with connect(stores[1]) as http:
            partial = body(history + results[:1], "partial", threadId=key.thread_id, state={})
            rejected = await http.post(RUN_PATH, json=partial)
            assert (rejected.status_code, rejected.json()["code"]) == (409, "TOOL_RESULTS_MISMATCH")
            assert await stores[0].load(key) == (snapshot, None)
            complete = body(history + results, "r2", threadId=key.thread_id, state={"value": 2})
            reply = decode(await http.post(RUN_PATH, json=complete))
            assert reply[-1]["type"] == "RUN_FINISHED"
        params = host.inputs[-1][3]
        assert [(a["request_id"], a["interrupt_id"]) for a in params["answers"]] == [
            ("call2", "interrupt2"), ("call1", "interrupt1"),
        ]
        assert params["run_context"]["state"] == {"value": 2}
        final, active = await stores[0].load(key)
        assert active is None and final["pending"] == []
        message_id = next(e["messageId"] for e in reply if e["type"] == "TEXT_MESSAGE_START")
        continued = history + results + [{"id": message_id, "role": "assistant", "content": "hello world"}, user("u2")]
        async with connect(stores[0]) as http:
            response = await http.post(RUN_PATH, json=body(continued, "r3", threadId=key.thread_id))
            assert decode(response)[-1]["type"] == "RUN_FINISHED"
        assert len(host.creates) == 1
        assert [entry[1] for entry in host.inputs] == [snapshot["session_id"]] * 3


class TestSqliteDbStore(DbStoreContract):
    @pytest.fixture
    async def handlers(self, monkeypatch, tmp_path):
        async with connected_handlers(lambda: SQLiteHandler(str(tmp_path / "ag-ui.db")), monkeypatch) as pair:
            yield pair

    async def test_readiness_rejects_tables_without_primary_key(self, handlers, stores):
        async with handlers[0].get_engine().begin() as conn:
            await conn.exec_driver_sql("ALTER TABLE ag_ui_runs RENAME TO old_runs")
            await conn.exec_driver_sql("CREATE TABLE ag_ui_runs AS SELECT * FROM old_runs")
        with pytest.raises(StorageUnavailableError, match="unexpected primary key on ag_ui_runs"):
            await stores[1].check_ready()

    @pytest.mark.parametrize("column, invalid", [
        ("key_json", '["wrong-principal","wrong-thread"]'),
        ("snapshot_json", "{bad-json"),
        ("snapshot_json", '{"schema_version":999}'),
    ])
    async def test_invalid_persisted_state_fails_closed(self, handlers, stores, key, column, invalid):
        owner = await stores[0].claim(key, "seed")
        await stores[0].save(owner, owner.snapshot, release=True)
        table = handlers[0].get_table("ag_ui_threads")
        async with handlers[0].get_engine().begin() as conn:
            await conn.execute(table.update().values({column: invalid}))
        with pytest.raises(StorageUnavailableError):
            await stores[1].load(key)
        with pytest.raises(StorageUnavailableError):
            await stores[1].claim(key, "other")

    async def test_duplicate_run_without_sqlite_extended_error_codes(self, stores, key, monkeypatch):
        # pysqlite3 does not export the stdlib's extended constraint constants.
        monkeypatch.delattr(sqlite3, "SQLITE_CONSTRAINT_PRIMARYKEY", raising=False)
        owner = await stores[0].claim(key, "run")
        await stores[0].save(owner, owner.snapshot, release=True)
        await assert_conflict(stores[1], key, "run", "DUPLICATE_RUN")
        assert await stores[0].load(key) == (owner.snapshot, None)

    async def test_unrelated_unique_constraint_is_not_a_duplicate_run(self, handlers, stores, key):
        owner = await stores[0].claim(key, "first")
        await stores[0].save(owner, owner.snapshot, release=True)
        async with handlers[0].get_engine().begin() as conn:
            await conn.exec_driver_sql("CREATE UNIQUE INDEX test_unique_thread ON ag_ui_runs (thread_key)")
        with pytest.raises(IntegrityError):
            await stores[1].claim(key, "second")
        assert await stores[0].load(key) == (owner.snapshot, None)

    async def test_run_key_mismatch_is_not_a_duplicate(self, handlers, stores, key):
        owner = await stores[0].claim(key, "run")
        await stores[0].save(owner, owner.snapshot, release=True)
        runs = handlers[0].get_table("ag_ui_runs")
        async with handlers[0].get_engine().begin() as conn:
            await conn.execute(runs.update().values(run_id_json='"different"'))
        with pytest.raises(StorageUnavailableError):
            await stores[1].claim(key, "run")
        assert await stores[1].load(key) == (owner.snapshot, None)

    @pytest.mark.parametrize("code, invalidated, failures, attempts", [
        (1213, False, 1, 2),       # MariaDB deadlock
        ("40001", False, 2, 3),   # PostgreSQL serialization failure
        ("40P01", False, 4, 3),   # stop after two retries
        ("40001", True, 1, 1),    # connection lost, outcome unknown
        (1064, False, 1, 1),       # unrelated DB failure
    ])
    async def test_only_aborted_transactions_are_retried(
        self, handlers, stores, key, code, invalidated, failures, attempts,
    ):
        calls = 0

        def interrupt(conn, cursor, statement, parameters, context, executemany):
            nonlocal calls
            if context.isinsert and context.compiled.statement.table.name == "ag_ui_runs":
                calls += 1
                if calls <= failures:
                    cause = RuntimeError(code)
                    if isinstance(code, str):
                        cause.sqlstate = code
                    raise DBAPIError(statement, parameters, cause, connection_invalidated=invalidated)

        engine = handlers[0].get_engine().sync_engine
        event.listen(engine, "after_cursor_execute", interrupt)
        try:
            if attempts > failures:
                owner = await stores[0].claim(key, "run")
                assert await stores[1].load(key) == (owner.snapshot, owner.request_id)
            else:
                with pytest.raises(DBAPIError):
                    await stores[0].claim(key, "run")
                await stores[1].claim(key, "run")
        finally:
            event.remove(engine, "after_cursor_execute", interrupt)
        assert calls == attempts
