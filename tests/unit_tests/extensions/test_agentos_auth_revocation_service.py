# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The revocation subscription's state machine, driven by an in-memory etcd stand-in.

The stand-in lets each test decide what etcd does next: what a snapshot holds,
whether a progress request is answered, when a stream ends or is compacted.
Timings are shortened so that the liveness and pause paths run in milliseconds.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
import pytest_asyncio

from agent_gateway.common.etcd.client import EtcdError, EtcdKv, EtcdRangeResult
from agent_gateway.extensions.agentos.auth_revocation import service as service_module
from agent_gateway.extensions.agentos.auth_revocation.event import DELETED_USER_PREFIX, DeletedUserMark
from agent_gateway.extensions.agentos.auth_revocation.service import RevocationSubscription, SubscriptionState
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    EtcdWatchCanceled,
    EtcdWatchClosed,
    WatchCreated,
    WatchDeleted,
    WatchMessage,
    WatchProgress,
    WatchPut,
)

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
BOB = "7a6c5d4e-3f2b-4c1d-8e0f-9a8b7c6d5e4f"
FAST = {
    # Short enough to exercise the liveness paths quickly, long enough that a
    # busy CI machine is not mistaken for a silent stream.
    "progress_interval_seconds": 0.1,
    "progress_timeout_seconds": 1.5,
    "reconnect_delays": (0.01, 0.02, 0.05),
}


def _key(username: str) -> bytes:
    return DELETED_USER_PREFIX + username.encode("utf-8")


def _mark_value(user_id: str = ALICE) -> bytes:
    return user_id.encode("utf-8")


def _put(username: str, user_id: str = ALICE, revision: int = 6) -> WatchPut:
    return WatchPut(
        key=_key(username),
        value=_mark_value(user_id),
        mod_revision=revision,
        revision=revision,
    )


class FakeStream:
    """One watch stream; a test pushes into it whatever etcd should do next."""

    def __init__(self, store: "FakeStore") -> None:
        self._store = store
        self._items: asyncio.Queue[WatchMessage | BaseException | None] = asyncio.Queue()
        self.progress_requests = 0
        self.closed = False

    def push(self, *messages: WatchMessage) -> None:
        for message in messages:
            self._items.put_nowait(message)

    def fail(self, error: BaseException) -> None:
        self._items.put_nowait(error)

    def request_progress(self) -> None:
        self.progress_requests += 1
        self._store.on_progress(self)

    async def messages(self) -> AsyncIterator[WatchMessage]:
        while True:
            item = await self._items.get()
            if item is None:
                raise EtcdWatchClosed("etcd ended the watch stream")
            if isinstance(item, BaseException):
                raise item
            yield item

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self.closed = True


class FakeStore:
    """etcd as the subscription sees it: a snapshot and the streams it opens."""

    def __init__(
        self,
        *,
        revision: int = 5,
        notifications: Sequence[bytes] = (),
        answer_progress: bool = True,
        snapshot_error: Exception | None = None,
    ) -> None:
        self.revision = revision
        self.notifications = list(notifications)
        self.snapshot_error = snapshot_error
        self.snapshot_calls = 0
        self.prefixes: list[bytes] = []
        self.streams: list[FakeStream] = []
        self.start_revisions: list[int] = []
        self.answer_progress = answer_progress

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        self.snapshot_calls += 1
        self.prefixes.append(prefix)
        if self.snapshot_error is not None:
            raise self.snapshot_error
        return EtcdRangeResult(
            kvs=[
                EtcdKv(key=_key("alice"), value=value, mod_revision=3)
                for index, value in enumerate(self.notifications)
            ],
            revision=self.revision,
        )

    def open_watch(self, prefix: bytes, *, start_revision: int) -> FakeStream:
        self.prefixes.append(prefix)
        self.start_revisions.append(start_revision)
        stream = FakeStream(self)
        self.streams.append(stream)
        return stream

    def on_progress(self, stream: FakeStream) -> None:
        if self.answer_progress:
            stream.push(WatchProgress(revision=self.revision))


@pytest_asyncio.fixture
async def make_subscription() -> AsyncIterator[Any]:
    made: list[RevocationSubscription] = []

    def make(store: FakeStore, **overrides: Any) -> RevocationSubscription:
        subscription = RevocationSubscription(store=store, **{**FAST, **overrides})
        made.append(subscription)
        return subscription

    yield make
    for subscription in made:
        await subscription.stop()


async def _until(condition: Any, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


async def _stream_of(store: FakeStore, count: int = 1) -> FakeStream:
    await _until(lambda: len(store.streams) >= count)
    return store.streams[count - 1]


async def _bring_ready(
    subscription: RevocationSubscription, store: FakeStore, count: int = 1
) -> FakeStream:
    """Let etcd confirm the ``count``-th stream and wait for the gate to open."""
    stream = await _stream_of(store, count)
    stream.push(WatchCreated(watch_id=0, revision=store.revision))
    assert await subscription.wait_until_ready(3.0)
    return stream


def _recorder() -> tuple[list[DeletedUserMark], Any]:
    seen: list[DeletedUserMark] = []

    async def on_revoke(mark: DeletedUserMark) -> None:
        seen.append(mark)

    return seen, on_revoke


def _states() -> tuple[list[tuple[SubscriptionState, int, str]], Any]:
    seen: list[tuple[SubscriptionState, int, str]] = []

    def on_state_change(state: SubscriptionState, epoch: int, reason: str) -> None:
        seen.append((state, epoch, reason))

    return seen, on_state_change


# ── Startup and snapshot ──────────────────────────────────────────────────────


async def test_startup_applies_the_snapshot_then_opens_the_gate_once_etcd_confirms(
    make_subscription: Any,
) -> None:
    store = FakeStore(notifications=[_mark_value()])
    revoked, on_revoke = _recorder()
    states, on_state_change = _states()
    subscription = make_subscription(store, on_revoke=on_revoke, on_state_change=on_state_change)

    await subscription.start()
    stream = await _stream_of(store)

    assert subscription.state is SubscriptionState.SYNCING
    assert not subscription.is_ready
    assert subscription.is_revoked(ALICE)
    assert [event.user_id for event in revoked] == [ALICE]
    assert store.start_revisions == [6]

    stream.push(WatchCreated(watch_id=0, revision=5))
    assert await subscription.wait_until_ready(3.0)

    assert [state for state, _epoch, _reason in states] == [
        SubscriptionState.SYNCING, SubscriptionState.READY,
    ]
    assert states[-1][1] == 1
    assert subscription.epoch == 1
    assert subscription.applied_revision == 5
    assert subscription.unready_since is None


async def test_an_empty_snapshot_still_needs_confirmation_and_progress(
    make_subscription: Any,
) -> None:
    store = FakeStore(answer_progress=False)
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _stream_of(store)

    stream.push(WatchCreated(watch_id=0, revision=5))
    await asyncio.sleep(0.1)
    assert subscription.state is SubscriptionState.SYNCING

    store.answer_progress = True
    assert await subscription.wait_until_ready(3.0)


async def test_the_gate_stays_closed_while_etcd_has_not_confirmed_the_watch(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    subscription = make_subscription(store, on_revoke=on_revoke)
    await subscription.start()
    await _stream_of(store)

    await _until(
        lambda: subscription.state is SubscriptionState.PAUSED
        and "did not confirm the watch" in subscription.reason
    )
    assert revoked == []


async def test_snapshot_without_a_revision_pauses(make_subscription: Any) -> None:
    store = FakeStore(revision=0)
    subscription = make_subscription(store)
    await subscription.start()

    await _until(lambda: "did not report a revision" in subscription.reason)

    assert subscription.state is SubscriptionState.PAUSED
    assert store.streams == []


# ── Events after the gate is open ─────────────────────────────────────────────


async def test_an_event_revokes_its_account_exactly_once(make_subscription: Any) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    subscription = make_subscription(store, on_revoke=on_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_put("alice"))
    await _until(lambda: bool(revoked))
    stream.push(_put("alice", revision=7))  # Published again with a new lease.
    stream.push(_put("alice2", revision=8))  # Another mark for the same account.
    await _until(lambda: subscription.applied_revision == 8)

    assert [mark.username for mark in revoked] == ["alice"]
    assert subscription.is_revoked(ALICE)
    assert not subscription.is_revoked(BOB)


async def test_deleting_a_mark_never_makes_its_account_valid_again(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_put("alice"))
    await _until(lambda: subscription.is_revoked(ALICE))
    stream.push(WatchDeleted(key=_key("alice"), mod_revision=7, revision=7))
    await _until(lambda: subscription.applied_revision == 7)
    await asyncio.sleep(0.05)

    assert subscription.is_revoked(ALICE)


async def test_a_mark_outlives_its_lease_and_is_then_dropped(
    make_subscription: Any,
) -> None:
    store = FakeStore(notifications=[_mark_value()])
    subscription = make_subscription(store, mark_retention_seconds=0.5)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(WatchDeleted(key=_key("alice"), mod_revision=6, revision=6))
    await _until(lambda: subscription.applied_revision == 6)
    assert subscription.is_revoked(ALICE)  # The notification is gone; its lease may not be.

    await _until(lambda: not subscription.is_revoked(ALICE))


async def test_a_reference_keeps_a_mark_until_it_is_released(make_subscription: Any) -> None:
    store = FakeStore(notifications=[_mark_value()])
    subscription = make_subscription(store, mark_retention_seconds=0.2)
    subscription.retain_user(ALICE)  # A handshake for this account is in flight.
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(WatchDeleted(key=_key("alice"), mod_revision=6, revision=6))
    await _until(lambda: subscription.applied_revision == 6)
    await asyncio.sleep(0.3)
    assert subscription.is_revoked(ALICE)

    subscription.release_user(ALICE)
    assert not subscription.is_revoked(ALICE)


async def test_a_mark_still_listed_by_a_new_snapshot_is_kept(make_subscription: Any) -> None:
    store = FakeStore(notifications=[_mark_value()])
    subscription = make_subscription(store, mark_retention_seconds=0.01)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.fail(EtcdWatchClosed("etcd ended the watch stream"))
    await _bring_ready(subscription, store, count=2)
    await asyncio.sleep(0.05)

    assert subscription.is_revoked(ALICE)


async def test_a_mark_a_new_snapshot_no_longer_lists_is_forgotten(
    make_subscription: Any,
) -> None:
    store = FakeStore(notifications=[_mark_value()])
    subscription = make_subscription(store, mark_retention_seconds=0.01)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    store.notifications = []  # The lease ran out while this process was not watching.
    stream.fail(EtcdWatchClosed("etcd ended the watch stream"))
    await _stream_of(store, 2)

    assert not subscription.is_revoked(ALICE)
    await _bring_ready(subscription, store, count=2)
    assert not subscription.is_revoked(ALICE)


async def test_a_malformed_mark_pauses_instead_of_being_skipped(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    states, on_state_change = _states()
    subscription = make_subscription(store, on_revoke=on_revoke, on_state_change=on_state_change)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(WatchPut(key=_key("alice"), value=b"not-a-uuid", mod_revision=6, revision=6))

    await _until(
        lambda: subscription.state is SubscriptionState.PAUSED
        and "DeletedUserMarkError" in subscription.reason
    )
    assert not subscription.is_ready
    assert revoked == []
    await _until(lambda: len(store.streams) == 2)  # A new round starts on its own.


async def test_a_failing_revoke_handler_pauses_the_subscription(make_subscription: Any) -> None:
    store = FakeStore()

    async def on_revoke(event: RevocationEvent) -> None:
        raise RuntimeError("connection index unavailable")

    subscription = make_subscription(store, on_revoke=on_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_put("alice"))

    await _until(
        lambda: subscription.state is SubscriptionState.PAUSED
        and "connection index unavailable" in subscription.reason
    )
    assert subscription.is_revoked(ALICE)


# ── Failures and recovery ─────────────────────────────────────────────────────


async def test_a_stream_that_ends_pauses_the_subscription_which_then_starts_a_new_round(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    states, on_state_change = _states()
    subscription = make_subscription(store, on_state_change=on_state_change)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    stream.push(_put("alice"))
    await _until(lambda: subscription.is_revoked(ALICE))

    stream.fail(EtcdWatchClosed("etcd ended the watch stream"))

    second = await _stream_of(store, 2)
    assert subscription.state is SubscriptionState.SYNCING
    assert not subscription.is_ready
    assert subscription.epoch == 2
    assert subscription.is_revoked(ALICE)  # What was revoked stays revoked across rounds.
    second.push(WatchCreated(watch_id=0, revision=5))
    assert await subscription.wait_until_ready(3.0)

    assert [(state, epoch) for state, epoch, _reason in states] == [
        (SubscriptionState.SYNCING, 1),
        (SubscriptionState.READY, 1),
        (SubscriptionState.PAUSED, 1),  # The round ends closed before cleanup starts.
        (SubscriptionState.PAUSED, 1),  # The reconnect delay leaves it paused.
        (SubscriptionState.SYNCING, 2),
        (SubscriptionState.READY, 2),
    ]
    assert stream.closed


async def test_a_compacted_watch_pauses_and_starts_over_from_a_fresh_snapshot(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    store.revision = 40
    stream.fail(
        EtcdWatchCanceled(
            reason="etcdserver: mvcc: required revision has been compacted", compact_revision=9
        )
    )

    await _until(
        lambda: subscription.state is SubscriptionState.PAUSED
        and "compacted" in subscription.reason
    )
    await _until(lambda: len(store.streams) == 2)
    assert store.snapshot_calls == 2
    assert store.start_revisions == [6, 41]


async def test_a_failing_snapshot_pauses_and_is_retried(make_subscription: Any) -> None:
    store = FakeStore(snapshot_error=EtcdError("etcd unreachable"))
    subscription = make_subscription(store)
    await subscription.start()

    await _until(lambda: store.snapshot_calls >= 3)
    assert subscription.state is SubscriptionState.PAUSED
    assert "etcd unreachable" in subscription.reason
    assert subscription.unready_since is not None

    store.snapshot_error = None
    await _bring_ready(subscription, store)

    assert store.start_revisions == [6]


async def test_a_silent_stream_pauses_the_subscription(make_subscription: Any) -> None:
    store = FakeStore()
    states, on_state_change = _states()
    subscription = make_subscription(store, on_state_change=on_state_change)
    await subscription.start()
    await _bring_ready(subscription, store)

    store.answer_progress = False
    await _until(
        lambda: subscription.state is SubscriptionState.PAUSED
        and "no verifiable progress" in subscription.reason
    )
    assert subscription.unready_since is not None
    assert SubscriptionState.READY not in [state for state, _epoch, _reason in states[-1:]]


async def test_a_silent_stream_is_detected_without_any_business_traffic(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    await _bring_ready(subscription, store)
    stream = store.streams[0]

    store.answer_progress = False
    await _until(lambda: subscription.state is SubscriptionState.PAUSED)

    assert stream.progress_requests >= 2  # Progress was asked for although nothing happened.


async def test_progress_is_requested_on_the_interval_while_ready(make_subscription: Any) -> None:
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    await _until(lambda: stream.progress_requests >= 5)
    assert subscription.is_ready


async def test_progress_is_not_requested_before_etcd_confirms_the_watch(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _stream_of(store)

    await asyncio.sleep(0.2)
    assert stream.progress_requests == 0

    stream.push(WatchCreated(watch_id=0, revision=5))
    await _until(lambda: stream.progress_requests >= 2)


async def test_a_slow_revoke_handler_does_not_delay_stall_detection(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    release = asyncio.Event()

    async def slow_revoke(event: RevocationEvent) -> None:
        await release.wait()

    subscription = make_subscription(store, on_revoke=slow_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    try:
        store.answer_progress = False
        stream.push(_put("alice"))  # Leaves the handler blocked inside the apply loop.

        await _until(
            lambda: subscription.state is SubscriptionState.PAUSED
            and "no verifiable progress" in subscription.reason
        )
    finally:
        release.set()


async def test_a_slow_revoke_handler_is_not_mistaken_for_a_silent_stream(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    release = asyncio.Event()

    async def slow_revoke(event: RevocationEvent) -> None:
        await release.wait()

    subscription = make_subscription(store, on_revoke=slow_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    try:
        stream.push(_put("alice"))
        # Progress keeps being answered while the handler is still blocked.
        await asyncio.sleep(0.5)
        assert stream.progress_requests >= 2
        assert subscription.state is SubscriptionState.READY
        assert not subscription.is_revoked(BOB)
    finally:
        release.set()
    await _until(lambda: subscription.is_revoked(ALICE))


async def test_events_ahead_of_the_progress_barrier_are_applied_before_the_gate_opens(
    make_subscription: Any,
) -> None:
    store = FakeStore(answer_progress=False)
    revoked, on_revoke = _recorder()
    subscription = make_subscription(store, on_revoke=on_revoke)
    await subscription.start()
    stream = await _stream_of(store)
    stream.push(WatchCreated(watch_id=0, revision=5))
    await _until(lambda: stream.progress_requests >= 1)
    assert not subscription.is_ready

    stream.push(_put("alice"), _put("bob", BOB, revision=7), WatchProgress(revision=7))

    assert await subscription.wait_until_ready(3.0)
    assert sorted(event.user_id for event in revoked) == sorted([ALICE, BOB])
    assert subscription.applied_revision == 7


async def test_the_gate_opens_only_after_progress_is_applied(make_subscription: Any) -> None:
    store = FakeStore(answer_progress=False)
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _stream_of(store)
    stream.push(WatchCreated(watch_id=0, revision=5))
    await _until(lambda: stream.progress_requests >= 1)
    await asyncio.sleep(0.1)
    assert not subscription.is_ready

    await _until(
        lambda: subscription.state is SubscriptionState.PAUSED
        and "no verifiable progress" in subscription.reason
    )


# ── Lifecycle ─────────────────────────────────────────────────────────────────


async def test_stop_closes_the_gate_and_ends_the_round(make_subscription: Any) -> None:
    store = FakeStore()
    states, on_state_change = _states()
    subscription = make_subscription(store, on_state_change=on_state_change)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    await subscription.stop()
    await subscription.stop()

    assert subscription.state is SubscriptionState.PAUSED
    assert subscription.reason == "stopped"
    assert subscription.unready_since is not None
    assert not await subscription.wait_until_ready(0.05)
    assert stream.closed
    assert _round_tasks() == []


async def test_stop_while_a_round_is_syncing_leaves_nothing_behind(make_subscription: Any) -> None:
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    await _stream_of(store)

    await subscription.stop()

    assert store.streams[0].closed
    assert _round_tasks() == []
    assert subscription.epoch == 1


async def test_wait_until_ready_times_out_while_the_gate_is_closed(make_subscription: Any) -> None:
    subscription = make_subscription(FakeStore())
    await subscription.start()

    assert not await subscription.wait_until_ready(0.05)


async def test_stop_closes_the_gate_even_when_a_callback_ignores_cancellation(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.2)
    store = FakeStore()
    released = asyncio.Event()

    async def stuck_revoke(event: RevocationEvent) -> None:
        while not released.is_set():
            try:
                await released.wait()
            except asyncio.CancelledError:  # A callback can refuse to be cancelled.
                continue

    subscription = make_subscription(store, on_revoke=stuck_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    stream.push(_put("alice"))
    try:
        await subscription.stop()

        assert subscription.state is SubscriptionState.PAUSED
        assert subscription.reason == "stopped"
        assert not await subscription.wait_until_ready(0.05)
    finally:
        released.set()  # Let the lingering round end instead of leaking past the test.
        await asyncio.sleep(0.05)


async def test_messages_that_pile_up_behind_a_stuck_handler_pause_the_subscription(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    released = asyncio.Event()

    async def stuck_revoke(event: RevocationEvent) -> None:
        await released.wait()

    subscription = make_subscription(store, on_revoke=stuck_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    try:
        stream.push(_put("alice"), _put("bob", BOB, revision=7))

        await _until(
            lambda: subscription.state is SubscriptionState.PAUSED
            and "waited" in subscription.reason
        )
    finally:
        released.set()

async def test_lookups_and_references_agree_on_uuid_case(make_subscription: Any) -> None:
    # A mark is stored lower-cased; callers may pass any case.
    store = FakeStore(notifications=[_mark_value(ALICE)])
    subscription = make_subscription(store, mark_retention_seconds=0.05)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    assert subscription.is_revoked(ALICE.upper())  # Lookup agrees on case.
    subscription.retain_user(ALICE.upper())  # A handshake under the upper-case form.
    stream.push(WatchDeleted(key=_key("alice"), mod_revision=6, revision=6))
    await _until(lambda: subscription.applied_revision == 6)
    await asyncio.sleep(0.05)
    assert subscription.is_revoked(ALICE)  # The reference holds under the other case.

    subscription.release_user(ALICE.upper())  # The paired release ends the reference.
    await _until(lambda: not subscription.is_revoked(ALICE))


async def test_a_stuck_revoke_during_the_snapshot_pauses_the_subscription(
    make_subscription: Any,
) -> None:
    store = FakeStore(notifications=[_mark_value()])
    released = asyncio.Event()

    async def stuck_revoke(mark: DeletedUserMark) -> None:
        await released.wait()

    subscription = make_subscription(store, on_revoke=stuck_revoke)
    try:
        await subscription.start()

        # Either the snapshot marks' wait times out, or the watch that has not
        # been confirmed yet does: both mean the watchdog covers this phase.
        await _until(
            lambda: subscription.state is SubscriptionState.PAUSED
            and (
                "waited" in subscription.reason
                or "did not confirm the watch" in subscription.reason
            )
        )
        assert (
            "waited" in subscription.reason
            or "did not confirm the watch" in subscription.reason
        )
        assert subscription.epoch == 1
    finally:
        released.set()


async def test_a_round_that_fails_closes_the_gate_before_the_callback_finishes(
    make_subscription: Any,
) -> None:
    # A callback that swallows cancellation must not keep READY in place.
    store = FakeStore()
    released = asyncio.Event()

    async def swallowing_revoke(mark: DeletedUserMark) -> None:
        while not released.is_set():
            try:
                await released.wait()
            except asyncio.CancelledError:
                continue

    subscription = make_subscription(store, on_revoke=swallowing_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    try:
        store.answer_progress = False
        await _until(lambda: subscription.state is SubscriptionState.PAUSED)
        # The gate closed on the first sign of the stall, while the applier
        # may still be inside the callback; READY is gone for good.
        assert not subscription.is_ready
        assert subscription.unready_since is not None
    finally:
        released.set()


async def test_a_queue_that_keeps_busy_is_not_mistaken_for_stalled(
    make_subscription: Any,
) -> None:
    # Every message is applied well within the timeout; only the oldest
    # unapplied wait may trigger a stall, and here none accumulates.
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    for revision in range(6, 14):
        stream.push(_put(f"alice-{revision}", revision=revision))
        await _until(lambda: subscription.applied_revision == revision)

    await asyncio.sleep(0.3)  # Several ticks of the watchdog pass.
    assert subscription.is_ready  # Busy, not stalled.


async def test_reconnects_start_from_the_shortest_delay(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeStore(snapshot_error=EtcdError("etcd unreachable"))  # Every round fails at once.
    failures: list[int] = []

    def spy(self: RevocationSubscription, count: int) -> float:
        failures.append(count)
        return 0.0

    monkeypatch.setattr(RevocationSubscription, "_reconnect_delay", spy)
    subscription = make_subscription(store)
    await subscription.start()

    await _until(lambda: len(failures) >= 2)

    assert failures[:2] == [1, 2]  # The first failure already waits the shortest delay.


async def test_an_async_state_observer_is_notified_and_a_failing_one_is_tolerated(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    seen: list[tuple[SubscriptionState, int]] = []

    async def on_state_change(state: SubscriptionState, epoch: int, reason: str) -> None:
        seen.append((state, epoch))
        raise RuntimeError("observer failed")

    subscription = make_subscription(store, on_state_change=on_state_change)
    await subscription.start()
    await _bring_ready(subscription, store)

    # The gate did not wait for the observer; its notifications catch up later.
    await _until(lambda: len(seen) >= 2)
    assert seen[:2] == [
        (SubscriptionState.SYNCING, 1),
        (SubscriptionState.READY, 1),
    ]


async def test_a_slow_async_observer_does_not_hold_the_gate_shut(make_subscription: Any) -> None:
    store = FakeStore()
    released = asyncio.Event()

    async def on_state_change(state: SubscriptionState, epoch: int, reason: str) -> None:
        if state is SubscriptionState.SYNCING:
            await released.wait()  # Still asleep when the gate opens.

    subscription = make_subscription(store, on_state_change=on_state_change)
    await subscription.start()
    stream = await _stream_of(store)

    stream.push(WatchCreated(watch_id=0, revision=5))
    assert await subscription.wait_until_ready(1.0)

    released.set()


@pytest.mark.parametrize(
    "overrides",
    [
        {"progress_interval_seconds": 0},
        {"progress_interval_seconds": 1.0, "progress_timeout_seconds": 1.0},
        {"progress_interval_seconds": 0.5, "progress_timeout_seconds": 0.1},
        {"reconnect_delays": ()},
    ],
)
def test_inconsistent_timings_are_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        RevocationSubscription(store=FakeStore(), **{**FAST, **overrides})


def _round_tasks() -> list[asyncio.Task[None]]:
    return [
        task
        for task in asyncio.all_tasks()
        if task.get_name().startswith("agentos-revocation")
    ]
