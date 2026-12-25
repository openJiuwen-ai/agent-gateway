# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The connection index: registration, teardown and the references it holds.

The tests drive a real subscription over an etcd stand-in, so the mark
lifecycle (notification leaving etcd, retention, references) is exercised
the way PR2's callers will see it, not by poking internals.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest_asyncio

from agent_gateway.common.etcd.client import EtcdKv, EtcdRangeResult
from agent_gateway.extensions.agentos.auth_revocation.connections import ConnectionIndex
from agent_gateway.extensions.agentos.auth_revocation.event import DELETION_PREFIX, user_deletion_key
from agent_gateway.extensions.agentos.auth_revocation.service import RevocationSubscription
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    WatchCreated,
    WatchDeleted,
    WatchMessage,
    WatchProgress,
    WatchPut,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
BOB = "7a6c5d4e-3f2b-4c1d-8e0f-9a8b7c6d5e4f"
PREFIX = DELETION_PREFIX
FAST = {
    "progress_interval_seconds": 0.1,
    "progress_timeout_seconds": 1.5,
    "reconnect_delays": (0.01, 0.02, 0.05),
}


def _key() -> bytes:
    return user_deletion_key(ALICE)


def _mark(user_id: str = ALICE) -> bytes:
    return json.dumps(
        {
            "user_id": user_id,
            "user_name": "alice",
            "scope": "user",
            "agent_type": "",
        }
    ).encode("utf-8")


class FakeStream:
    """One watch stream; a test pushes into it whatever etcd should do next."""

    def __init__(self, store: "FakeStore") -> None:
        self._store = store
        self._items: asyncio.Queue[WatchMessage | BaseException | None] = asyncio.Queue()

    def push(self, *messages: WatchMessage) -> None:
        for message in messages:
            self._items.put_nowait(message)

    def request_progress(self) -> None:
        self._store.on_progress(self)

    async def messages(self) -> AsyncIterator[WatchMessage]:
        while True:
            item = await self._items.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        pass


class FakeStore:
    """etcd as the subscription sees it: a snapshot and the streams it opens."""

    def __init__(
        self,
        *,
        revision: int = 5,
        notifications: Sequence[bytes] = (),
    ) -> None:
        self.revision = revision
        self.notifications = list(notifications)
        self.streams: list[FakeStream] = []

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        return EtcdRangeResult(
            kvs=[
                EtcdKv(key=_key(), value=value, mod_revision=3)
                for value in self.notifications
            ],
            revision=self.revision,
        )

    def open_watch(self, prefix: bytes, *, start_revision: int) -> FakeStream:
        stream = FakeStream(self)
        self.streams.append(stream)
        return stream

    def on_progress(self, stream: FakeStream) -> None:
        stream.push(WatchProgress(revision=self.revision))


async def _until(condition: Any, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


async def _make_ready(
    store: FakeStore, subscription: RevocationSubscription
) -> FakeStream:
    await subscription.start()
    await _until(lambda: store.streams)
    stream = store.streams[0]
    stream.push(WatchCreated(watch_id=0, revision=store.revision))
    assert await subscription.wait_until_ready(3.0)
    return stream


@pytest_asyncio.fixture
async def running() -> AsyncIterator[tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]]]:
    """A subscription that is ready, plus an index wired to it."""
    store = FakeStore()
    subscription = RevocationSubscription(store=store, **FAST)
    index: ConnectionIndex[Any] = ConnectionIndex(subscription)
    await _make_ready(store, subscription)
    try:
        yield subscription, store, index
    finally:
        await subscription.stop()


# ── Registration and teardown ─────────────────────────────────────────────────


async def test_a_registration_admits_a_live_account_and_lists_it(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    _subscription, _store, index = running
    websocket = object()

    assert index.register(ALICE, websocket) is True
    assert index.connections(ALICE) == (websocket,)


async def test_a_revoked_account_is_refused_and_leaves_no_reference_behind() -> None:
    # A short retention makes the prune condition reachable within the test.
    store = FakeStore()
    subscription = RevocationSubscription(store=store, mark_retention_seconds=0.05, **FAST)
    index: ConnectionIndex[Any] = ConnectionIndex(subscription)
    stream = await _make_ready(store, subscription)
    try:
        stream.push(WatchPut(key=_key(), value=_mark(), mod_revision=6, revision=6))
        await _until(lambda: subscription.is_revoked(ALICE))
        websocket = object()

        assert index.register(ALICE, websocket) is False  # The handshake is refused.
        assert index.connections(ALICE) == ()

        # The refused handshake must not pin the mark: once the notification
        # has left etcd and the retention has run out, the mark is pruned.
        stream.push(WatchDeleted(key=_key(), mod_revision=7, revision=7))
        await _until(lambda: not subscription.is_revoked(ALICE))
    finally:
        await subscription.stop()


async def test_many_connections_of_one_account_are_all_registered(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    _subscription, _store, index = running
    first, second = object(), object()

    assert index.register(ALICE, first) and index.register(ALICE, second)
    assert index.connections(ALICE) == (first, second)


async def test_registering_the_same_connection_twice_takes_one_reference(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    subscription, store, index = running
    websocket = object()
    index.register(ALICE, websocket)
    index.register(ALICE, websocket)  # A repeated handshake for the same socket.

    assert index.connections(ALICE) == (websocket,)

    # One release must end the single reference: the mark that arrives now may
    # be pruned once its notification has left etcd (nothing pins it anymore).
    index.unregister(ALICE, websocket)
    assert index.connections(ALICE) == ()
    stream = store.streams[0]
    stream.push(WatchPut(key=_key(), value=_mark(), mod_revision=6, revision=6))
    await _until(lambda: subscription.is_revoked(ALICE))
    stream.push(WatchDeleted(key=_key(), mod_revision=7, revision=7))
    await _until(lambda: subscription.applied_revision == 7)
    assert subscription.is_revoked(ALICE)  # Retention keeps it; the reference does not.


async def test_unregister_removes_the_connection_and_forgets_the_account(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    _subscription, _store, index = running
    websocket = object()
    index.register(ALICE, websocket)

    index.unregister(ALICE, websocket)

    assert index.connections(ALICE) == ()
    assert index.user_ids() == ()


async def test_unregister_of_something_never_registered_does_nothing(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    subscription, _store, index = running
    before = subscription.epoch

    index.unregister(ALICE, object())
    index.unregister(BOB, object())

    assert subscription.epoch == before  # No state was disturbed.


# ── References against the mark lifecycle ─────────────────────────────────────


async def test_a_live_connection_keeps_the_mark_after_its_notification_expires() -> None:
    # The connection registers before the mark exists, then the notification
    # arrives and is deleted; the connection's reference keeps the mark alive.
    # A short retention lets the drop happen within the test.
    store = FakeStore()
    subscription = RevocationSubscription(store=store, mark_retention_seconds=0.1, **FAST)
    index: ConnectionIndex[Any] = ConnectionIndex(subscription)
    stream = await _make_ready(store, subscription)
    try:
        websocket = object()
        assert index.register(ALICE, websocket)

        # The mark appears via the watch, then expires.
        stream.push(WatchPut(key=_key(), value=_mark(), mod_revision=6, revision=6))
        await _until(lambda: subscription.is_revoked(ALICE))
        stream.push(WatchDeleted(key=_key(), mod_revision=7, revision=7))
        await _until(lambda: subscription.applied_revision == 7)

        index.unregister(ALICE, websocket)  # The last reference leaves.
        await _until(lambda: not subscription.is_revoked(ALICE))
    finally:
        await subscription.stop()


async def test_the_mark_survives_until_the_last_connection_is_gone() -> None:
    # Two connections; the mark lives until both are gone. A short retention
    # lets the drop happen within the test.
    store = FakeStore()
    subscription = RevocationSubscription(store=store, mark_retention_seconds=0.1, **FAST)
    index: ConnectionIndex[Any] = ConnectionIndex(subscription)
    stream = await _make_ready(store, subscription)
    try:
        first, second = object(), object()
        assert index.register(ALICE, first) and index.register(ALICE, second)

        stream.push(WatchPut(key=_key(), value=_mark(), mod_revision=6, revision=6))
        await _until(lambda: subscription.is_revoked(ALICE))
        stream.push(WatchDeleted(key=_key(), mod_revision=7, revision=7))
        await _until(lambda: subscription.applied_revision == 7)

        index.unregister(ALICE, first)
        await asyncio.sleep(0.05)
        assert subscription.is_revoked(ALICE)  # One reference still pins it.

        index.unregister(ALICE, second)
        await _until(lambda: not subscription.is_revoked(ALICE))
    finally:
        await subscription.stop()


# ── Case handling and listings ────────────────────────────────────────────────


async def test_the_index_agrees_with_the_subscription_on_uuid_case(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    _subscription, _store, index = running
    websocket = object()

    assert index.register(ALICE.upper(), websocket) is True
    assert index.connections(ALICE.lower()) == (websocket,)
    assert index.user_ids() == (ALICE,)

    index.unregister(ALICE.upper(), websocket)
    assert index.connections(ALICE) == ()


async def test_user_ids_lists_accounts_with_connections_sorted(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    _subscription, _store, index = running

    index.register(BOB, object())
    index.register(ALICE, object())

    assert index.user_ids() == (ALICE, BOB)
    assert index.connections("nobody") == ()


async def test_all_connections_lists_every_account_in_a_stable_order(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    # Accounts come in the order of ``user_ids``, and each account's
    # connections in registration order: what the close-everything action
    # walks when the subscription has been paused for too long.
    _subscription, _store, index = running
    first, second, third = object(), object(), object()

    index.register(BOB, third)
    index.register(ALICE, first)
    index.register(ALICE, second)

    assert index.all_connections() == (first, second, third)


async def test_the_index_is_available_until_the_assembler_says_otherwise(
    running: tuple[RevocationSubscription, FakeStore, ConnectionIndex[Any]],
) -> None:
    # The index carries the fact, not the policy: the assembler clears it
    # when the tolerance for a pause runs out, and sets it again once the
    # subscription is ready.
    _subscription, _store, index = running

    assert index.is_available is True
    index.set_available(False)
    assert index.is_available is False
    index.set_available(True)
    assert index.is_available is True
