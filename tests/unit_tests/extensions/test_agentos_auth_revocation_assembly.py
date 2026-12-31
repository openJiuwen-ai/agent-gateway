# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Assemble the revocation subscription and everything that acts on its records.

The tests check where the assembly happens (the AgentOS appliance runtime
with etcd endpoints, and nowhere else), and what the assembled runtime does:
a deleted account has its connections closed, its cron jobs cleaned up and
its instances stopped; a deleted sandbox only has its instance stopped.
Startup waits for the first complete view of the records and fails when
there is none; shutdown ends the subscription first and then waits for the
cleanup in flight.

The subscription is real; etcd, the cron controller and the router are
stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import fields
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from agent_gateway.application.services import GatewayServices
from agent_gateway.common.etcd.client import EtcdError, EtcdJsonClient, EtcdRangeResult
from agent_gateway.extensions.agentos.auth_revocation import assembly, service
from agent_gateway.extensions.agentos.auth_revocation.assembly import (
    RevocationRuntime,
    assemble_revocation,
)
from agent_gateway.extensions.agentos.auth_revocation.close import (
    REVOKED_CLOSE_CODE,
    REVOKED_CLOSE_REASON,
)
from agent_gateway.extensions.agentos.auth_revocation.event import (
    instance_deletion_key,
    user_deletion_key,
)
from agent_gateway.extensions.agentos.auth_revocation.service import SubscriptionState
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    WatchCreated,
    WatchProgress,
    WatchPut,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
BOB = "7a6c5d4e-3f2b-4c1d-8e0f-9a8b7c6d5e4f"
ENDPOINTS = {"gateway": {"cron": {"etcd_endpoints": ["http://127.0.0.1:2379"]}}}


@pytest.fixture
def agentos_appliance(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The deployment where accounts are deleted through etcd."""
    monkeypatch.setenv("JIUWENSWARM_RUNTIME_PROFILE", "agentos")
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)
    return ENDPOINTS


class _Stream:
    """One watch stream. etcd confirms it at once and answers every progress request."""

    def __init__(self, revision: int) -> None:
        self.revision = revision
        self.items: asyncio.Queue[WatchProgress | WatchPut] = asyncio.Queue()
        self.items.put_nowait(WatchCreated(watch_id=1, revision=revision))

    def push(self, *messages: WatchProgress | WatchPut) -> None:
        for message in messages:
            self.items.put_nowait(message)

    def request_progress(self) -> None:
        self.push(WatchProgress(revision=self.revision))

    async def messages(self) -> AsyncIterator[WatchCreated | WatchProgress | WatchPut]:
        while True:
            yield await self.items.get()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Store:
    """etcd as the subscription sees it: an empty snapshot, and a new stream per round."""

    revision = 5

    def __init__(self) -> None:
        self.streams: list[_Stream] = []

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        return EtcdRangeResult(kvs=[], revision=self.revision)

    def open_watch(self, prefix: bytes, *, start_revision: int) -> _Stream:
        stream = _Stream(self.revision)
        self.streams.append(stream)
        return stream

    def push(self, *messages: WatchProgress | WatchPut) -> None:
        # What etcd sends on the stream of the current round. With no round
        # open there is no stream to send it on.
        if self.streams:
            self.streams[-1].push(*messages)


class _UnreachableStore(_Store):
    """etcd as it is while it is down: every attempt to read it fails."""

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        raise EtcdError("etcd is unreachable")


class _ClosableStore(_Store):
    def __init__(self) -> None:
        super().__init__()
        self.aclose = AsyncMock()


class _CronController:
    """The cron controller as the cleaner uses it: ``job`` accounts have one job.

    A ``gate`` holds every delete until it is set, the way a store that does
    not answer would.
    """

    def __init__(self, *, job: bool = False, gate: asyncio.Event | None = None) -> None:
        self.job = job
        self.gate = gate
        self.listed: list[str] = []
        self.purged: list[str] = []

    async def jobs_of_user(self, user_id: str) -> list[SimpleNamespace]:
        self.listed.append(user_id)
        return [SimpleNamespace(id="job-1", user_id=user_id)] if self.job else []

    async def purge_job(self, job_id: str) -> bool:
        if self.gate is not None:
            await self.gate.wait()
        self.purged.append(job_id)
        return True


class _Router:
    def __init__(self) -> None:
        self.stopped: list[tuple[str, ...]] = []

    async def stop_user_instances(self, username: str) -> bool:
        self.stopped.append(("user", username))
        return True

    async def stop_instance(self, username: str, agent_type: str, inst_id: str) -> bool:
        self.stopped.append(("instance", username, agent_type, inst_id))
        return True


class _Connection:
    def __init__(self) -> None:
        self.closed: list[tuple[int, str]] = []

    async def close(self, *, code: int, reason: str) -> None:
        self.closed.append((code, reason))


def _user_record(user_id: str, username: str, revision: int) -> WatchPut:
    value = json.dumps(
        {"user_id": user_id, "user_name": username, "scope": "user", "agent_type": ""}
    ).encode("utf-8")
    return WatchPut(key=user_deletion_key(user_id), value=value, mod_revision=revision, revision=revision)


def _sandbox_record(user_id: str, username: str, agent_type: str, inst_id: str, revision: int) -> WatchPut:
    value = json.dumps(
        {
            "user_id": user_id,
            "user_name": username,
            "scope": "sandbox",
            "agent_type": agent_type,
        }
    ).encode("utf-8")
    key = instance_deletion_key(user_id, inst_id)
    return WatchPut(key=key, value=value, mod_revision=revision, revision=revision)


async def _until(condition: Callable[[], bool], timeout: float = 5) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


def _runtime(store: _Store, *, cron: _CronController | None = None, router: _Router | None = None) -> RevocationRuntime:
    return RevocationRuntime(store=store, agent_client=router or _Router(), cron_controller=cron or _CronController())


# ── Where the assembly happens ───────────────────────────────────────────────


def test_nothing_is_assembled_outside_the_agentos_appliance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Personal editions and the plain enterprise edition do not delete
    # accounts through etcd; they behave as before.
    monkeypatch.delenv("JIUWENSWARM_RUNTIME_PROFILE", raising=False)
    monkeypatch.delenv("JIUWENSWARM_EDITION", raising=False)

    assert assemble_revocation(config=ENDPOINTS, agent_client=_Router(), cron_controller=_CronController()) is None


def test_nothing_is_assembled_without_etcd_endpoints(
    agentos_appliance: dict[str, Any], caplog: pytest.LogCaptureFixture,
) -> None:
    # There is nowhere to read the deletion records from. That is a
    # deployment matter and is said once, not a reason to refuse to start.
    with caplog.at_level(logging.WARNING, logger=assembly.logger.name):
        runtime = assemble_revocation(
            config={"gateway": {"cron": {"etcd_endpoints": []}}},
            agent_client=_Router(), cron_controller=_CronController(),
        )

    assert runtime is None
    assert "revocation.not_assembled" in caplog.text


def test_nothing_is_assembled_for_the_enterprise_edition(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The enterprise edition keeps its behaviour, whatever profile it runs with.
    monkeypatch.setenv("JIUWENSWARM_EDITION", "enterprise")

    assert assemble_revocation(
        config=agentos_appliance, agent_client=_Router(), cron_controller=_CronController(),
    ) is None


def test_the_runtime_reads_the_endpoints_the_cron_store_uses(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    stores: list[SimpleNamespace] = []

    def store(endpoints: list[str]) -> _Store:
        stores.append(SimpleNamespace(endpoints=endpoints))
        return _Store()

    monkeypatch.setattr(assembly, "EtcdRevocationStore", store)

    runtime = assemble_revocation(
        config=agentos_appliance, agent_client=_Router(), cron_controller=_CronController(),
    )

    assert isinstance(runtime, RevocationRuntime)
    assert [store.endpoints for store in stores] == [["http://127.0.0.1:2379"]]


# ── What the assembled runtime does ──────────────────────────────────────────


async def test_a_deleted_account_loses_its_connections_cron_jobs_and_instances() -> None:
    store = _Store()
    cron = _CronController(job=True)  # The account has one job.
    router = _Router()
    runtime = _runtime(store, cron=cron, router=router)
    connection = _Connection()
    await runtime.start()
    assert runtime.gate.register(ALICE, connection)  # A valid account is admitted.

    store.push(_user_record(ALICE, "alice", 6))
    # Closing, deleting and stopping run in three background jobs; wait for each.
    await _until(lambda: bool(connection.closed) and bool(cron.purged) and bool(router.stopped))

    assert connection.closed == [(REVOKED_CLOSE_CODE, REVOKED_CLOSE_REASON)]
    assert runtime.gate.is_revoked(ALICE)
    assert cron.listed == ["alice", ALICE]  # The account's jobs are read under both of its identities.
    assert cron.purged == ["job-1"]
    assert router.stopped == [("user", "alice")]
    await runtime.stop()


async def test_a_deleted_sandbox_only_stops_that_instance() -> None:
    store = _Store()
    cron = _CronController()
    router = _Router()
    runtime = _runtime(store, cron=cron, router=router)
    connection = _Connection()
    await runtime.start()
    runtime.gate.register(ALICE, connection)

    store.push(_sandbox_record(ALICE, "alice", "jiuwenswarm", "sandbox-7", 6))
    await _until(lambda: bool(router.stopped))

    assert router.stopped == [("instance", "alice", "jiuwenswarm", "sandbox-7")]
    assert connection.closed == []  # The account is still valid.
    assert not runtime.gate.is_revoked(ALICE)
    assert cron.purged == []
    await runtime.stop()


async def test_a_new_round_has_the_cron_cleaner_go_over_its_accounts_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # While the subscription is paused, jobs may be left behind that the
    # cleaner is waiting to try again. Once the view is whole again they are
    # gone over at once, not after their next retry delay.
    retried: list[int] = []

    class Cleaner:
        def __init__(self, controller: Any) -> None:
            pass

        async def on_revoke(self, mark: Any) -> None:
            pass

        def retry_now(self) -> None:
            retried.append(1)

        async def drain(self) -> None:
            pass

        async def aclose(self) -> None:
            pass

    monkeypatch.setattr(assembly, "CronCleaner", Cleaner)
    runtime = _runtime(_Store())

    runtime._on_state_change(SubscriptionState.PAUSED, 2, "stream closed")
    runtime._on_state_change(SubscriptionState.SYNCING, 3, "reconnecting")
    assert retried == []
    runtime._on_state_change(SubscriptionState.READY, 3, "")
    assert retried == [1]


# ── Startup and shutdown ─────────────────────────────────────────────────────


def _assembled(config: dict[str, Any]) -> RevocationRuntime:
    runtime = assemble_revocation(config=config, agent_client=_Router(), cron_controller=_CronController())
    assert runtime is not None
    return runtime


@pytest.mark.parametrize("recovers", [True, False], ids=["reconnect", "startup-timeout"])
async def test_owned_store_releases_the_snapshot_client_only_at_shutdown(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch, recovers: bool,
) -> None:
    requests: list[str] = []

    def reply(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if len(requests) == 1 or not recovers:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(200, json={"header": {"revision": "5"}, "kvs": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
    close = AsyncMock(wraps=client.aclose)
    factory = Mock(return_value=client)
    monkeypatch.setattr(client, "aclose", close)
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    monkeypatch.setattr(assembly.EtcdRevocationStore, "open_watch", lambda *a, **kw: _Stream(5))
    monkeypatch.setattr(assembly, "STARTUP_READY_TIMEOUT_SECONDS", 1 if recovers else 0.05)
    if recovers:
        monkeypatch.setattr(service.RevocationSubscription, "_reconnect_delay", lambda *_: 0)
    runtime = _assembled(agentos_appliance)
    try:
        if recovers:
            await runtime.start()
            assert requests == ["/v3/kv/range"] * 2
            assert not client.is_closed
            await runtime.stop()
        else:
            with pytest.raises(RuntimeError, match="revocation subscription is not ready"):
                await runtime.start()
            assert requests == ["/v3/kv/range"]
        assert client.is_closed
        await runtime.stop()
        factory.assert_called_once()
        close.assert_awaited_once()
    finally:
        if not client.is_closed:
            await client.aclose()


async def test_an_injected_etcd_store_keeps_its_shared_kv_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kv = EtcdJsonClient(["http://127.0.0.1:2379"])
    read = AsyncMock(return_value=EtcdRangeResult(kvs=[], revision=5))
    close = AsyncMock()
    monkeypatch.setattr(kv, "range", read)
    monkeypatch.setattr(kv, "aclose", close)
    store = assembly.EtcdRevocationStore(kv.endpoints, kv_client=kv)
    monkeypatch.setattr(store, "open_watch", lambda *a, **kw: _Stream(5))
    runtime = RevocationRuntime(store=store, agent_client=_Router(), cron_controller=_CronController())
    await runtime.start()
    await runtime.stop()
    read.assert_awaited_once()
    close.assert_not_awaited()
    await store.aclose()
    close.assert_awaited_once()


async def test_owned_store_rollback_before_start_never_opens_http(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = Mock()
    monkeypatch.setattr(httpx, "AsyncClient", factory)
    await _assembled(agentos_appliance).stop()
    factory.assert_not_called()


async def test_owned_store_cannot_reopen_after_terminal_stop(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _ClosableStore()
    monkeypatch.setattr(assembly, "EtcdRevocationStore", lambda **kw: store)
    runtime = _assembled(agentos_appliance)
    await runtime.start()
    await runtime.stop()
    with pytest.raises(asyncio.InvalidStateError, match="stopped"):
        await runtime.start()
    assert len(store.streams) == 1
    store.aclose.assert_awaited_once()


async def test_owned_store_close_failure_does_not_hide_failed_start(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    store = _ClosableStore()
    monkeypatch.setattr(store, "snapshot", AsyncMock(side_effect=EtcdError("unreachable")))
    store.aclose.side_effect = OSError("close failed")
    monkeypatch.setattr(assembly, "EtcdRevocationStore", lambda **kw: store)
    monkeypatch.setattr(assembly, "STARTUP_READY_TIMEOUT_SECONDS", 0.05)
    runtime = _assembled(agentos_appliance)
    with pytest.raises(RuntimeError, match="revocation subscription is not ready"):
        await runtime.start()
    await runtime.stop()
    store.aclose.assert_awaited_once()
    assert "revocation.store_close_failed" in caplog.text


async def test_owned_store_is_released_even_if_executor_stop_fails(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _ClosableStore()
    monkeypatch.setattr(assembly, "EtcdRevocationStore", lambda **kw: store)
    runtime = _assembled(agentos_appliance)
    await runtime.start()
    monkeypatch.setattr(assembly.InstanceStopDispatcher, "stop", AsyncMock(side_effect=OSError("executor")))
    with pytest.raises(OSError, match="executor"):
        await runtime.stop()
    store.aclose.assert_awaited_once()


async def test_owned_store_rollback_preserves_start_error_when_executor_stop_fails(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    store = _ClosableStore()
    monkeypatch.setattr(assembly, "EtcdRevocationStore", lambda **kw: store)
    runtime = _assembled(agentos_appliance)
    monkeypatch.setattr(runtime.subscription, "wait_until_ready", AsyncMock(side_effect=ValueError("startup")))
    monkeypatch.setattr(assembly.InstanceStopDispatcher, "stop", AsyncMock(side_effect=OSError("executor")))
    with pytest.raises(ValueError, match="startup"):
        await runtime.start()
    store.aclose.assert_awaited_once()
    assert "startup rollback failed" in caplog.text


async def test_injected_store_timeout_keeps_the_original_stop_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _ClosableStore()
    runtime = _runtime(store)
    monkeypatch.setattr(runtime.subscription, "wait_until_ready", AsyncMock(return_value=False))
    monkeypatch.setattr(assembly.InstanceStopDispatcher, "stop", AsyncMock(side_effect=OSError("executor")))
    with pytest.raises(OSError, match="executor"):
        await runtime.start()
    store.aclose.assert_not_awaited()


async def test_owned_store_close_survives_cancelled_waiter_and_timeout(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def close() -> None:
        entered.set()
        await release.wait()
        finished.set()

    store = _ClosableStore()
    store.aclose.side_effect = close
    monkeypatch.setattr(assembly, "EtcdRevocationStore", lambda **kw: store)
    runtime = _assembled(agentos_appliance)
    await runtime.start()
    first = asyncio.create_task(runtime.stop())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        monkeypatch.setattr(assembly, "SHUTDOWN_DRAIN_TIMEOUT_SECONDS", 0.05)
        await asyncio.wait_for(runtime.stop(), timeout=1)
        assert "revocation.store_close_timeout" in caplog.text
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    finally:
        release.set()
        await asyncio.gather(first, return_exceptions=True)
    await runtime.stop()
    assert finished.is_set()
    store.aclose.assert_awaited_once()


async def test_owned_store_rejects_late_snapshot_after_cancelled_start(
    agentos_appliance: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release = asyncio.Event(), asyncio.Event()

    class LateStore(_ClosableStore):
        reader: asyncio.Task[Any] | None = None

        async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
            self.reader = asyncio.current_task()
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                await release.wait()
            return await super().snapshot(prefix)

    store = LateStore()
    monkeypatch.setattr(assembly, "EtcdRevocationStore", lambda **kw: store)
    monkeypatch.setattr(service, "_STOP_TIMEOUT_SECONDS", 0.05)
    runtime = _assembled(agentos_appliance)
    starting = asyncio.create_task(runtime.start())
    await asyncio.wait_for(entered.wait(), timeout=1)
    try:
        starting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await starting
        store.aclose.assert_awaited_once()
        release.set()
        assert store.reader is not None
        done, _ = await asyncio.wait({store.reader}, timeout=1)
        assert done and store.reader.cancelled()
        assert not store.streams and not runtime.subscription.is_ready
    finally:
        release.set()
        await runtime.stop()


async def test_startup_waits_for_the_first_complete_view() -> None:
    store = _Store()
    runtime = _runtime(store)
    assert not runtime.subscription.is_ready

    await runtime.start()

    assert runtime.subscription.is_ready
    await runtime.stop()


async def test_startup_fails_when_there_is_no_complete_view(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Serving without knowing which accounts are deleted is not an option:
    # the process does not start, and says why.
    monkeypatch.setattr(assembly, "STARTUP_READY_TIMEOUT_SECONDS", 0.2)
    store = _UnreachableStore()
    runtime = _runtime(store)

    with (
        caplog.at_level(logging.ERROR, logger=assembly.logger.name),
        pytest.raises(RuntimeError, match="revocation subscription is not ready"),
    ):
        await runtime.start()

    assert "revocation.start_timeout" in caplog.text
    assert not runtime.subscription.is_ready
    assert runtime.gate.register("some-account", _Connection())  # Stopped, and nothing is marked.
    store.push(_user_record(ALICE, "alice", 6))  # Nothing is listening any more.
    await asyncio.sleep(0.05)
    assert not runtime.gate.is_revoked(ALICE)


async def test_shutdown_ends_the_subscription_first_and_waits_for_the_cleanup_in_flight() -> None:
    store = _Store()
    released = asyncio.Event()
    cron = _CronController(job=True, gate=released)
    runtime = _runtime(store, cron=cron)
    await runtime.start()
    store.push(_user_record(ALICE, "alice", 6))
    await _until(lambda: "alice" in cron.listed)

    stopping = asyncio.create_task(runtime.stop())
    await _until(lambda: not runtime.subscription.is_ready)
    for _ in range(5):
        await asyncio.sleep(0)
    assert not stopping.done()  # The job's delete is still in flight.

    released.set()
    await asyncio.wait_for(stopping, timeout=5)

    assert cron.purged == ["job-1"]
    await runtime.stop()  # Safe to call again.


async def test_shutdown_gives_up_on_a_cleanup_that_does_not_finish(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # A delete that hangs does not keep the process up. It is given up after
    # the shutdown's bound, and said; the record is read again at the next start.
    monkeypatch.setattr(assembly, "SHUTDOWN_DRAIN_TIMEOUT_SECONDS", 0.2)
    store = _Store()
    cron = _CronController(job=True, gate=asyncio.Event())  # Never released.
    runtime = _runtime(store, cron=cron)
    await runtime.start()
    store.push(_user_record(ALICE, "alice", 6))
    await _until(lambda: "alice" in cron.listed)

    with caplog.at_level(logging.WARNING, logger=assembly.logger.name):
        await asyncio.wait_for(runtime.stop(), timeout=5)

    assert "revocation.stop_timeout" in caplog.text
    assert cron.purged == []


async def test_nothing_is_cleaned_up_after_shutdown() -> None:
    store = _Store()
    cron = _CronController()
    runtime = _runtime(store, cron=cron)
    await runtime.start()
    await runtime.stop()

    store.push(_user_record(ALICE, "alice", 6))
    await asyncio.sleep(0.05)

    assert not runtime.gate.is_revoked(ALICE)
    assert cron.listed == []


async def test_services_stop_the_revocation_before_the_rest() -> None:
    events: list[str] = []

    def stop(name: str) -> Callable[[], Any]:
        async def invoke() -> None:
            events.append(name)

        return invoke

    async def wait() -> None:
        await asyncio.Event().wait()

    services = GatewayServices(*[None for _ in fields(GatewayServices)])
    services.revocation = SimpleNamespace(stop=stop("revocation"))
    services.cron_startup = SimpleNamespace(stop=stop("cron-preparation"))
    services.cron_scheduler = SimpleNamespace(stop=stop("cron"))
    services.channel_manager = SimpleNamespace(stop_dispatch=stop("dispatch"))
    services.heartbeat_service = SimpleNamespace(stop=stop("health"))
    services.message_handler = SimpleNamespace(stop_forwarding=stop("forwarding"))
    services.extension_manager = SimpleNamespace(shutdown_all_extensions=stop("extensions"))
    services.extension_registry = SimpleNamespace(aclose=stop("callbacks"))
    services.client = SimpleNamespace(disconnect=stop("client"))
    services._hold_release_task = asyncio.create_task(wait())
    services._cleanup_task = asyncio.create_task(wait())

    await services.stop()

    assert events == [
        "revocation", "cron-preparation", "cron", "dispatch", "health", "forwarding", "extensions", "callbacks", "client",
    ]


async def test_services_stop_even_when_the_revocation_does_not() -> None:
    events: list[str] = []

    async def fail() -> None:
        raise RuntimeError("etcd is unreachable")

    def stop(name: str) -> AsyncMock:
        return AsyncMock(side_effect=lambda: events.append(name))

    async def wait() -> None:
        await asyncio.Event().wait()

    services = GatewayServices(*[None for _ in fields(GatewayServices)])
    services.revocation = SimpleNamespace(stop=fail)
    services.cron_startup = SimpleNamespace(stop=stop("cron-preparation"))
    services.cron_scheduler = SimpleNamespace(stop=stop("cron"))
    services.channel_manager = SimpleNamespace(stop_dispatch=AsyncMock())
    services.heartbeat_service = SimpleNamespace(stop=AsyncMock())
    services.message_handler = SimpleNamespace(stop_forwarding=AsyncMock())
    services.extension_manager = SimpleNamespace(shutdown_all_extensions=AsyncMock())
    services.extension_registry = SimpleNamespace(aclose=AsyncMock())
    services.client = SimpleNamespace(disconnect=stop("client"))
    services._hold_release_task = asyncio.create_task(wait())
    services._cleanup_task = asyncio.create_task(wait())

    await services.stop()

    assert events == ["cron-preparation", "cron", "client"]


# ── A pause that outlasts the tolerance ──────────────────────────────────────


def _paused(runtime: RevocationRuntime, state: SubscriptionState, epoch: int, reason: str) -> None:
    # The subscription's own notification, sent by hand so that its timing is the test's.
    runtime._on_state_change(state, epoch, reason)


async def test_a_pause_within_the_tolerance_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    # A brief pause (a reconnect) is nothing a client should notice.
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.2)
    store = _Store()
    runtime = _runtime(store)
    connection = _Connection()
    await runtime.start()
    runtime.gate.register(ALICE, connection)

    _paused(runtime, SubscriptionState.PAUSED, 2, "stream closed")
    await asyncio.sleep(0.1)
    _paused(runtime, SubscriptionState.READY, 3, "watch confirmed")
    await asyncio.sleep(0.3)  # Longer than the tolerance, counted from the pause.

    assert runtime.gate.is_available
    assert connection.closed == []
    await runtime.stop()


async def test_a_pause_beyond_the_tolerance_stops_serving(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Past the tolerance the process has not seen the deletions of that time.
    # It closes every connection it holds and lets the entries answer 503.
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.1)
    store = _Store()
    runtime = _runtime(store)
    alice, bob = _Connection(), _Connection()
    await runtime.start()
    runtime.gate.register(ALICE, alice)
    runtime.gate.register(BOB, bob)

    with caplog.at_level(logging.ERROR, logger=assembly.logger.name):
        _paused(runtime, SubscriptionState.PAUSED, 2, "EtcdError: etcd is unreachable")
        await _until(lambda: bool(alice.closed) and bool(bob.closed))

    assert not runtime.gate.is_available
    assert alice.closed == [(1013, "account status unavailable")]
    assert bob.closed == alice.closed
    assert "revocation.paused_too_long" in caplog.text
    assert "etcd is unreachable" in caplog.text  # With the subscription's own reason.
    await runtime.stop()


async def test_serving_resumes_when_the_subscription_is_ready_again(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.1)
    store = _Store()
    runtime = _runtime(store)
    await runtime.start()

    with caplog.at_level(logging.INFO, logger=assembly.logger.name):
        _paused(runtime, SubscriptionState.PAUSED, 2, "stream closed")
        await _until(lambda: not runtime.gate.is_available)
        _paused(runtime, SubscriptionState.READY, 4, "watch confirmed")

    assert runtime.gate.is_available
    assert "revocation.available" in caplog.text
    await runtime.stop()


async def test_the_clock_of_a_pause_does_not_restart_with_a_new_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Paused, trying again, paused again: it is one pause until a round
    # succeeds, and the tolerance counts from the first time it began.
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.2)
    store = _Store()
    runtime = _runtime(store)
    await runtime.start()

    _paused(runtime, SubscriptionState.PAUSED, 2, "stream closed")
    await asyncio.sleep(0.15)
    _paused(runtime, SubscriptionState.SYNCING, 3, "subscribing")
    await asyncio.sleep(0.1)
    _paused(runtime, SubscriptionState.PAUSED, 3, "EtcdError: etcd is unreachable")
    await asyncio.sleep(0.05)

    assert not runtime.gate.is_available
    await runtime.stop()


async def test_nothing_is_closed_a_second_time_while_the_pause_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.05)
    closings: list[int] = []
    real = assembly.close_all_connections

    async def counted(index: Any) -> int:
        closings.append(1)
        return await real(index)

    monkeypatch.setattr(assembly, "close_all_connections", counted)
    store = _Store()
    runtime = _runtime(store)
    await runtime.start()

    _paused(runtime, SubscriptionState.PAUSED, 2, "stream closed")
    await asyncio.sleep(0.1)
    _paused(runtime, SubscriptionState.SYNCING, 3, "subscribing")
    _paused(runtime, SubscriptionState.PAUSED, 3, "EtcdError: etcd is unreachable")
    await asyncio.sleep(0.2)

    assert closings == [1]
    await runtime.stop()


async def test_stopping_cancels_the_clock_of_a_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    # A pause that begins as the process stops ends with it: nothing is
    # closed for it afterwards.
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.1)
    store = _Store()
    runtime = _runtime(store)
    await runtime.start()
    _paused(runtime, SubscriptionState.PAUSED, 2, "stream closed")

    await runtime.stop()
    await asyncio.sleep(0.3)

    assert runtime.gate.is_available


async def test_a_pause_does_not_run_out_while_the_subscription_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The clock is disarmed before the subscription's own stop is awaited,
    # so a pause that would run out during that wait does not: no
    # "paused too long" of a process that is on its way out.
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.05)
    store = _Store()
    runtime = _runtime(store)
    connection = _Connection()
    await runtime.start()
    runtime.gate.register(ALICE, connection)
    _paused(runtime, SubscriptionState.PAUSED, 2, "stream closed")
    # The subscription's stop holds: the real one can wait for the stream's
    # end, which is when the subscription notifies its own last pause.
    real_stop = runtime.subscription.stop

    async def held_stop() -> None:
        _paused(runtime, SubscriptionState.PAUSED, 2, "stopped")
        await asyncio.sleep(0.2)  # Longer than the tolerance.

    runtime.subscription.stop = held_stop  # type: ignore[method-assign]

    try:
        await runtime.stop()
    finally:
        runtime.subscription.stop = real_stop  # type: ignore[method-assign]
    await asyncio.sleep(0.1)

    assert runtime.gate.is_available
    assert connection.closed == []


async def test_a_round_before_serving_is_not_a_pause(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    # Startup waits for the first round with the same thirty seconds as the
    # pause tolerance, and its failures notify the same states. Those rounds
    # are not pauses: startup refusing to serve is reported as the startup
    # timeout, not as a pause that ran out.
    monkeypatch.setattr(assembly, "STARTUP_READY_TIMEOUT_SECONDS", 0.15)
    monkeypatch.setattr(assembly, "PAUSE_TOLERANCE_SECONDS", 0.05)
    runtime = _runtime(_UnreachableStore())

    with (
        caplog.at_level(logging.ERROR, logger=assembly.logger.name),
        pytest.raises(RuntimeError, match="revocation subscription is not ready"),
    ):
        await runtime.start()
    await asyncio.sleep(0.1)

    assert "revocation.start_timeout" in caplog.text
    assert "revocation.paused_too_long" not in caplog.text
    assert runtime.gate.is_available  # Never stopped serving: it never served.
