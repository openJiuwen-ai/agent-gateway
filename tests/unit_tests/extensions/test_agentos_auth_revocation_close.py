# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Closing the connections of a deleted account, and of every account while
the subscription has been paused for too long.

The tests register stand-in connections on a real index and run the close
action on it: what gets closed and with which code, what is passed over,
and that one connection's failure or refusal to finish leaves the others
and the account's revocation untouched. They also check that the closing
runs in the background: the subscription's callback returns before a slow
connection has been closed, and the account's connections are closed once
more if the record arrives again meanwhile. One test runs the real
subscription with the closer: another account's record that arrives behind
a slow one is applied without waiting for the closing, and the closing is
not cut short when it takes longer than the subscription's watchdog.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from types import SimpleNamespace
from typing import Any, Self

import pytest

from agent_gateway.common.etcd.client import EtcdRangeResult
from agent_gateway.extensions.agentos.auth_revocation import close as close_module
from agent_gateway.extensions.agentos.auth_revocation.close import (
    REVOKED_CLOSE_CODE,
    REVOKED_CLOSE_REASON,
    UNAVAILABLE_CLOSE_CODE,
    UNAVAILABLE_CLOSE_REASON,
    ConnectionCloser,
    close_account_connections,
    close_all_connections,
)
from agent_gateway.extensions.agentos.auth_revocation.connections import ConnectionIndex
from agent_gateway.extensions.agentos.auth_revocation.event import user_deletion_key
from agent_gateway.extensions.agentos.auth_revocation.service import (
    RevocationSubscription,
)
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    WatchCreated,
    WatchMessage,
    WatchProgress,
    WatchPut,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
BOB = "7a6c5d4e-3f2b-4c1d-8e0f-9a8b7c6d5e4f"
TIMINGS = {
    # The same shortened timings as the subscription's own tests: the watchdog
    # gives up on a message that waits for 1.5 seconds.
    "progress_interval_seconds": 0.1,
    "progress_timeout_seconds": 1.5,
    "reconnect_delays": (0.01, 0.02, 0.05),
}


class _Subscription:
    """Only what the index consults: reference counts and revocation."""

    def __init__(self) -> None:
        self.revoked: set[str] = set()
        self.references: dict[str, int] = {}

    def retain_user(self, user_id: str) -> None:
        self.references[user_id] = self.references.get(user_id, 0) + 1

    def release_user(self, user_id: str) -> None:
        remaining = self.references.get(user_id, 0) - 1
        if remaining > 0:
            self.references[user_id] = remaining
        else:
            self.references.pop(user_id, None)

    def is_revoked(self, user_id: str) -> bool:
        return str(user_id).strip().lower() in self.revoked


class Connection:
    """Records how it was closed; can be told to fail, to hang, to wait once, or to be slow."""

    def __init__(
        self, *, fail: bool = False, hang: bool = False, first_waits_for: asyncio.Event | None = None,
        delay: float = 0.0,
    ) -> None:
        self.fail = fail
        self.hang = hang
        self.first_waits_for = first_waits_for
        self.delay = delay
        self.closes: list[tuple[int, str]] = []

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closes.append((code, reason))
        if self.first_waits_for is not None and len(self.closes) == 1:
            await self.first_waits_for.wait()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.hang:
            await asyncio.Event().wait()
        if self.fail:
            raise ConnectionError("peer already gone")


class HttpRequest:
    """A proxied request: registered with the index, nothing to close."""

    is_http_outbound = True


def _index(*connections: Any, user_id: str = ALICE) -> tuple[ConnectionIndex[Any], _Subscription]:
    subscription = _Subscription()
    index: ConnectionIndex[Any] = ConnectionIndex(subscription)  # type: ignore[arg-type]
    for connection in connections:
        assert index.register(user_id, connection)
    return index, subscription


async def test_every_connection_of_the_account_is_closed_with_1008() -> None:
    first, second = Connection(), Connection()
    index, _ = _index(first, second)

    closed = await close_account_connections(index, ALICE)

    assert closed == 2
    assert first.closes == [(REVOKED_CLOSE_CODE, REVOKED_CLOSE_REASON)]
    assert second.closes == first.closes
    assert REVOKED_CLOSE_CODE == 1008


async def test_other_accounts_are_not_touched() -> None:
    alice = Connection()
    index, _ = _index(alice)
    bob = Connection()
    assert index.register(BOB, bob)

    await close_account_connections(index, ALICE)

    assert bob.closes == []


async def test_the_uuid_is_matched_case_insensitively() -> None:
    # The index normalises the UUID; the close action must not miss an
    # account because the record spelled its UUID differently.
    alice = Connection()
    index, _ = _index(alice)

    assert await close_account_connections(index, ALICE.upper()) == 1


async def test_something_without_a_close_is_passed_over() -> None:
    # An in-flight proxied HTTP request is registered but cannot be closed;
    # the entries stop delivering to it by themselves.
    request = HttpRequest()
    socket = Connection()
    index, _ = _index(request, socket)

    assert await close_account_connections(index, ALICE) == 1
    assert socket.closes != []


async def test_a_failing_close_does_not_stop_the_others(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken, healthy = Connection(fail=True), Connection()
    index, _ = _index(broken, healthy)

    with caplog.at_level(logging.WARNING, logger=close_module.logger.name):
        assert await close_account_connections(index, ALICE) == 1  # Only the healthy one counts.
    assert healthy.closes != []
    assert "revocation.close_failed" in caplog.text
    assert "ConnectionError: peer already gone" in caplog.text  # With the reason.


async def test_a_close_that_does_not_finish_is_abandoned() -> None:
    stuck, healthy = Connection(hang=True), Connection()
    index, _ = _index(stuck, healthy)

    closed = await asyncio.wait_for(close_account_connections(index, ALICE), timeout=30)

    assert closed == 1
    assert healthy.closes != []
    assert stuck.closes != []  # It was asked to close; it just never answered.


async def test_running_the_action_again_closes_what_is_still_registered() -> None:
    # The account is revoked once, but a caller may run the action again: a
    # connection whose close did not finish is still registered. The count
    # says how many closes returned normally, not how many frames were sent;
    # an adapter whose connection is already closed returns normally as well.
    alice = Connection()
    index, _ = _index(alice)

    assert await close_account_connections(index, ALICE) == 1
    assert await close_account_connections(index, ALICE) == 1

    assert len(alice.closes) == 2


# ── In the background ────────────────────────────────────────────────────────


def _mark(user_id: str = ALICE) -> Any:
    return SimpleNamespace(user_id=user_id)


async def test_the_callback_returns_before_a_slow_connection_is_closed() -> None:
    # Closing waits on the network. The subscription must not wait with it.
    alice = Connection(hang=True)
    index, _ = _index(alice)
    closer = ConnectionCloser(index)

    await closer.on_revoke(_mark())  # Returns although the close never finishes.

    assert alice.closes == []  # The job has not even started.
    await closer.aclose()


async def test_the_connections_are_closed_by_the_background_job() -> None:
    alice = Connection()
    index, _ = _index(alice)
    bob = Connection()
    index.register(BOB, bob)
    closer = ConnectionCloser(index)

    await closer.on_revoke(_mark())
    await closer.drain()

    assert alice.closes == [(REVOKED_CLOSE_CODE, REVOKED_CLOSE_REASON)]
    assert bob.closes == []  # Another account's connections are left alone.


async def test_a_record_that_arrives_again_closes_the_account_once_more() -> None:
    # The account is still being closed when its record is applied again (a
    # new round after a reconnect). No second job starts; the connections are
    # closed once more when the first job has finished, so one registered in
    # the meantime is not left out.
    signal = asyncio.Event()
    alice = Connection(first_waits_for=signal)
    index, _ = _index(alice)
    closer = ConnectionCloser(index)
    await closer.on_revoke(_mark())
    for _ in range(5):
        await asyncio.sleep(0)
    assert len(alice.closes) == 1

    await closer.on_revoke(_mark())
    signal.set()
    await closer.drain()

    assert len(alice.closes) == 2


async def test_drain_waits_for_a_slow_connection_up_to_its_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    stuck, healthy = Connection(hang=True), Connection()
    index, _ = _index(stuck, healthy)
    monkeypatch.setattr(close_module, "CLOSE_TIMEOUT_SECONDS", 0.05)
    closer = ConnectionCloser(index)

    with caplog.at_level(logging.WARNING, logger=close_module.logger.name):
        await closer.on_revoke(_mark())
        await asyncio.wait_for(closer.drain(), timeout=5)

    assert healthy.closes != [] and stuck.closes != []
    assert "revocation.close_timed_out" in caplog.text


async def test_closing_gives_up_on_the_job_without_waiting_for_the_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck = Connection(hang=True)
    index, _ = _index(stuck)
    monkeypatch.setattr(close_module, "CLOSE_TIMEOUT_SECONDS", 30.0)
    closer = ConnectionCloser(index)
    await closer.on_revoke(_mark())
    for _ in range(5):
        await asyncio.sleep(0)

    await asyncio.wait_for(closer.aclose(), timeout=5)

    await asyncio.wait_for(closer.drain(), timeout=5)  # Nothing is left to wait for.


# ── Together with the subscription ───────────────────────────────────────────


class _Store:
    """etcd as the subscription sees it: an empty snapshot and one open stream."""

    revision = 5

    def __init__(self) -> None:
        self.items: asyncio.Queue[WatchMessage] = asyncio.Queue()
        self.streams = 0

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        return EtcdRangeResult(kvs=[], revision=self.revision)

    def open_watch(self, prefix: bytes, *, start_revision: int) -> _Store:
        self.streams += 1
        return self  # The store doubles as its only stream.

    def push(self, *messages: WatchMessage) -> None:
        for message in messages:
            self.items.put_nowait(message)

    def request_progress(self) -> None:
        self.push(WatchProgress(revision=self.revision))

    async def messages(self) -> AsyncIterator[WatchMessage]:
        while True:
            yield await self.items.get()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


def _record(user_id: str, username: str, revision: int) -> WatchPut:
    value = json.dumps(
        {"user_id": user_id, "user_name": username, "scope": "user", "agent_type": ""}
    ).encode("utf-8")
    return WatchPut(key=user_deletion_key(user_id), value=value, mod_revision=revision, revision=revision)


async def _until(condition: Callable[[], bool], timeout: float) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


async def test_a_record_behind_a_slow_account_is_applied_without_waiting_for_its_closing() -> None:
    # Reported in review: A's five connections each take a while to close, and
    # B's record arrives right behind A's. B must be revoked and closed while
    # A's connections are still being closed, the subscription must not pause,
    # and every one of A's connections must still be closed. With the closing
    # done inside the callback, the watchdog paused the subscription after the
    # third connection and B waited for a new round.
    store = _Store()
    alice = [Connection(delay=0.4) for _ in range(5)]  # Two seconds altogether.
    bob = Connection()
    index, _ = _index(*alice)
    assert index.register(BOB, bob)
    closer = ConnectionCloser(index)
    subscription = RevocationSubscription(store=store, on_revoke=closer.on_revoke, **TIMINGS)
    try:
        await subscription.start()
        await _until(lambda: store.streams == 1, timeout=3.0)
        store.push(WatchCreated(watch_id=0, revision=store.revision))
        assert await subscription.wait_until_ready(3.0)
        epoch = subscription.epoch

        store.push(_record(ALICE, "alice", 6), _record(BOB, "bob", 7))

        await _until(lambda: bool(bob.closes), timeout=1.0)  # Sooner than the watchdog.
        assert subscription.is_revoked(BOB)
        assert sum(bool(connection.closes) for connection in alice) < 5  # A is still being closed.
        await asyncio.wait_for(closer.drain(), timeout=10)

        assert [connection.closes for connection in alice] == [
            [(REVOKED_CLOSE_CODE, REVOKED_CLOSE_REASON)]
        ] * 5
        assert bob.closes == [(REVOKED_CLOSE_CODE, REVOKED_CLOSE_REASON)]
        assert subscription.is_ready and subscription.epoch == epoch  # No pause, no new round.
    finally:
        await subscription.stop()
        await closer.aclose()


# ── While the subscription has been paused for too long ──────────────────────


async def test_every_connection_of_every_account_is_closed_with_1013() -> None:
    alice = Connection()
    index, _ = _index(alice)
    bob, request = Connection(), HttpRequest()
    assert index.register(BOB, bob) and index.register(BOB, request)

    closed = await close_all_connections(index)

    assert closed == 2  # The proxied request has nothing to close.
    assert UNAVAILABLE_CLOSE_CODE == 1013
    assert alice.closes == [(UNAVAILABLE_CLOSE_CODE, UNAVAILABLE_CLOSE_REASON)]
    assert bob.closes == alice.closes


async def test_closing_everything_survives_a_connection_that_unregisters_itself() -> None:
    # Closing a connection makes its entry unregister it. The action takes
    # the whole list first, so the index changing under it loses nothing.
    index, _ = _index()

    class Leaving(Connection):
        async def close(self, code: int = 1000, reason: str = "") -> None:
            await super().close(code=code, reason=reason)
            index.unregister(ALICE, self)

    first, second = Leaving(), Connection()
    assert index.register(ALICE, first) and index.register(ALICE, second)

    assert await close_all_connections(index) == 2
    assert second.closes != []


async def test_a_failing_or_stuck_connection_does_not_stop_the_others(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(close_module, "CLOSE_TIMEOUT_SECONDS", 0.2)
    broken, stuck, healthy = Connection(fail=True), Connection(hang=True), Connection()
    index, _ = _index(broken)
    assert index.register(BOB, stuck) and index.register(BOB, healthy)

    with caplog.at_level(logging.WARNING, logger=close_module.logger.name):
        closed = await asyncio.wait_for(close_all_connections(index), timeout=30)

    assert closed == 1  # Only the healthy one answered.
    assert healthy.closes != []
    assert "revocation.unavailable_close_failed" in caplog.text
    assert "revocation.unavailable_close_timed_out" in caplog.text
