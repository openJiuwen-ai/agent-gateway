# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The revocation subscription's state machine, driven by an in-memory etcd stand-in.

The stand-in lets each test decide what etcd does next: what a snapshot holds,
whether a progress request is answered, when a stream ends or is compacted.
Timings are shortened so that the liveness and pause paths run in milliseconds.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
import pytest_asyncio

from agent_gateway.common.etcd.client import EtcdError, EtcdKv, EtcdRangeResult
from agent_gateway.extensions.agentos.auth_revocation import service as service_module
from agent_gateway.extensions.agentos.auth_revocation.event import (
    DELETION_PREFIX,
    DeletionMark,
    DeletionScope,
    instance_deletion_key,
    user_deletion_key,
)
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


def _user_key(user_id: str = ALICE) -> bytes:
    # An account's record is published under the account alone, an instance's
    # record under the account and the instance.
    return user_deletion_key(user_id)


def _inst_key(inst_id: str = "i1", user_id: str = ALICE) -> bytes:
    return instance_deletion_key(user_id, inst_id)


def _mark_value(
    user_id: str = ALICE, username: str = "alice", scope: str = "user", agent_type: str = ""
) -> bytes:
    return json.dumps(
        {
            "user_id": user_id,
            "user_name": username,
            "scope": scope,
            "agent_type": agent_type,
        }
    ).encode("utf-8")


def _put(
    username: str = "alice",
    user_id: str = ALICE,
    revision: int = 6,
    inst_id: str | None = None,
    **fields: Any,
) -> WatchPut:
    """A record for *username* that etcd sends at *revision*.

    It is an instance's record when *inst_id* is given, the account's otherwise.
    """
    key = _inst_key(inst_id, user_id) if inst_id else _user_key(user_id)
    return WatchPut(
        key=key,
        value=_mark_value(user_id, username, **fields),
        mod_revision=revision,
        revision=revision,
    )


def _sandbox_put(inst_id: str, agent_type: str, revision: int = 6) -> WatchPut:
    return _put(revision=revision, inst_id=inst_id, scope="sandbox", agent_type=agent_type)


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
    """etcd as the subscription sees it: a snapshot and the streams it opens.

    The snapshot lists ``notifications``, each under a key of its own, unless
    a test supplies ``records`` as explicit ``(key, value, mod_revision)``.
    """

    def __init__(
        self,
        *,
        revision: int = 5,
        notifications: Sequence[bytes] = (),
        answer_progress: bool = True,
        snapshot_error: Exception | None = None,
        records: Sequence[tuple[bytes, bytes, int]] | None = None,
    ) -> None:
        self.revision = revision
        self.notifications = list(notifications)
        self.records = records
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
        if self.records is not None:
            kvs = [EtcdKv(key=key, value=value, mod_revision=mod) for key, value, mod in self.records]
        else:
            kvs = [
                EtcdKv(key=_key_of(index, value), value=value, mod_revision=3)
                for index, value in enumerate(self.notifications)
            ]
        return EtcdRangeResult(kvs=kvs, revision=self.revision)

    def open_watch(self, prefix: bytes, *, start_revision: int) -> FakeStream:
        self.prefixes.append(prefix)
        self.start_revisions.append(start_revision)
        stream = FakeStream(self)
        self.streams.append(stream)
        return stream

    def on_progress(self, stream: FakeStream) -> None:
        if self.answer_progress:
            stream.push(WatchProgress(revision=self.revision))


def _key_of(index: int, value: bytes) -> bytes:
    """The key a notification in a snapshot is listed under: by its scope."""
    scope = json.loads(value).get("scope")
    return _inst_key(f"i{index}") if scope == "sandbox" else _user_key()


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


def _recorder() -> tuple[list[DeletionMark], Any]:
    seen: list[DeletionMark] = []

    async def on_revoke(mark: DeletionMark) -> None:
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
    stream.push(_put("alice", revision=7))  # The account's record written again.
    await _until(lambda: subscription.applied_revision == 7)

    assert [mark.username for mark in revoked] == ["alice"]
    assert revoked[0].key == _user_key()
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
    stream.push(WatchDeleted(key=_user_key(), mod_revision=7, revision=7))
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

    stream.push(WatchDeleted(key=_user_key(), mod_revision=6, revision=6))
    await _until(lambda: subscription.applied_revision == 6)
    assert subscription.is_revoked(ALICE)  # The notification is gone; its lease may not be.

    await _until(lambda: not subscription.is_revoked(ALICE))


async def test_a_reference_keeps_a_mark_until_it_is_released(make_subscription: Any) -> None:
    store = FakeStore(notifications=[_mark_value()])
    subscription = make_subscription(store, mark_retention_seconds=0.2)
    subscription.retain_user(ALICE)  # A handshake for this account is in flight.
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(WatchDeleted(key=_user_key(), mod_revision=6, revision=6))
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


async def test_a_malformed_record_is_skipped_and_the_subscription_keeps_serving(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    subscription = make_subscription(store, on_revoke=on_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    # One record the management plane wrote wrong, then a well-formed one.
    stream.push(
        WatchPut(key=_user_key(), value=b"not-a-record", mod_revision=6, revision=6),
        WatchPut(key=_user_key(), value=_mark_value(), mod_revision=7, revision=7),
    )
    await _until(lambda: revoked)

    assert subscription.is_ready
    assert subscription.state is SubscriptionState.READY
    assert subscription.is_revoked(ALICE)
    assert len(store.streams) == 1  # No round was restarted.


async def test_records_published_at_other_keys_are_ignored(make_subscription: Any) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    subscription = make_subscription(store, on_revoke=on_revoke)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    # Keys that share the watched prefix without being a record's key are
    # ignored without a word.
    stream.push(
        WatchPut(key=DELETION_PREFIX + b"-backup", value=_mark_value(), mod_revision=6, revision=6),
        WatchPut(key=_inst_key("", ALICE), value=_mark_value(), mod_revision=7, revision=7),
        WatchPut(key=_inst_key("i1") + b"/extra", value=_mark_value(), mod_revision=8, revision=8),
    )
    await _until(lambda: subscription.applied_revision == 8)
    assert revoked == []

    # A record whose key and value disagree, on the account or on what was
    # deleted, is skipped with a warning; no account is touched.
    stream.push(WatchPut(key=_inst_key("i9", BOB), value=_mark_value(), mod_revision=9, revision=9))
    stream.push(WatchPut(key=_inst_key("i9"), value=_mark_value(), mod_revision=10, revision=10))
    stream.push(
        WatchPut(key=_user_key(), value=_mark_value(scope="sandbox", agent_type="team"), mod_revision=11, revision=11)
    )
    await _until(lambda: subscription.applied_revision == 11)
    assert revoked == []
    assert not subscription.is_revoked(BOB)

    stream.push(_put("alice", ALICE, revision=12))
    await _until(lambda: revoked)

    assert [event.user_id for event in revoked] == [ALICE]
    assert subscription.is_ready
    assert len(store.streams) == 1  # No round was restarted.


async def test_every_record_a_snapshot_lists_is_applied(make_subscription: Any) -> None:
    # A process that was not watching for a while finds every deletion that
    # is still in etcd, each under its own key.
    store = FakeStore(
        records=[
            (_user_key(BOB), _mark_value(BOB, "bob"), 3),
            (_inst_key("i1"), _mark_value(scope="sandbox", agent_type="team"), 4),
            (_user_key(), _mark_value(), 5),
        ]
    )
    revoked, on_revoke = _recorder()
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(
        store, on_revoke=on_revoke, on_sandbox_delete=on_sandbox_delete
    )
    await subscription.start()

    await _until(lambda: len(revoked) == 2 and deleted)

    assert sorted(event.user_id for event in revoked) == sorted([ALICE, BOB])
    assert {event.key for event in revoked} == {_user_key(), _user_key(BOB)}
    assert [mark.key for mark in deleted] == [_inst_key("i1")]
    assert [mark.agent_type for mark in deleted] == ["team"]


def _sandbox_recorder() -> tuple[list[DeletionMark], Any]:
    seen: list[DeletionMark] = []

    async def on_sandbox_delete(mark: DeletionMark) -> None:
        seen.append(mark)

    return seen, on_sandbox_delete


async def test_a_sandbox_record_stops_the_sandbox_without_revoking_the_user(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(
        store, on_revoke=on_revoke, on_sandbox_delete=on_sandbox_delete
    )
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_sandbox_put("s1", "jiuwenswarm"))
    await _until(lambda: deleted)

    assert deleted[0].scope is DeletionScope.SANDBOX
    assert deleted[0].agent_type == "jiuwenswarm"
    assert deleted[0].user_id == ALICE
    assert revoked == []
    assert not subscription.is_revoked(ALICE)
    assert subscription.is_ready


async def test_two_sandbox_deletions_of_one_account_are_both_applied(
    make_subscription: Any,
) -> None:
    # Each instance has its own key, so the second does not replace the first.
    store = FakeStore()
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(store, on_sandbox_delete=on_sandbox_delete)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_sandbox_put("i1", "team"), _sandbox_put("i2", "jiuwenswarm", revision=7))
    await _until(lambda: len(deleted) == 2)

    assert [mark.agent_type for mark in deleted] == ["team", "jiuwenswarm"]


async def test_a_sandbox_record_read_again_after_a_reconnect_is_applied_once(
    make_subscription: Any,
) -> None:
    store = FakeStore(notifications=[_mark_value(scope="sandbox", agent_type="jiuwenswarm")])
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(store, on_sandbox_delete=on_sandbox_delete)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    assert len(deleted) == 1  # Applied from the snapshot.
    stream.push(_sandbox_put("i0", "jiuwenswarm", revision=3))  # Delivered again.
    await asyncio.sleep(0.05)
    stream.fail(EtcdWatchClosed("etcd ended the watch stream"))
    await _stream_of(store, 2)
    await _bring_ready(subscription, store, count=2)  # The next snapshot still lists it.
    await asyncio.sleep(0.05)

    assert len(deleted) == 1


async def test_sandbox_records_in_a_snapshot_are_applied_whatever_order_it_lists_them_in(
    make_subscription: Any,
) -> None:
    # etcd lists keys in order of the key, not of the revision; one record
    # must not be mistaken for another because of the revisions.
    store = FakeStore(
        records=[
            (_inst_key("i2"), _mark_value(scope="sandbox", agent_type="team"), 9),
            (_inst_key("i1"), _mark_value(scope="sandbox", agent_type="jiuwenswarm"), 4),
        ]
    )
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(store, on_sandbox_delete=on_sandbox_delete)
    await subscription.start()

    await _until(lambda: len(deleted) == 2)

    assert sorted(mark.agent_type for mark in deleted) == ["jiuwenswarm", "team"]


async def test_an_instance_deleted_again_is_stopped_again(make_subscription: Any) -> None:
    # Within the lease an instance can be deleted, created again and deleted
    # again. The second deletion rewrites the same key at a new revision, and
    # is a new deletion: it must not be mistaken for the first one read again.
    store = FakeStore()
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(store, on_sandbox_delete=on_sandbox_delete)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_sandbox_put("i1", "team", revision=6))
    await _until(lambda: len(deleted) == 1)
    stream.push(_sandbox_put("i1", "team", revision=9))
    await _until(lambda: len(deleted) == 2)

    assert [mark.revision for mark in deleted] == [6, 9]


async def test_a_sandbox_record_is_forgotten_once_its_key_leaves_etcd(
    make_subscription: Any,
) -> None:
    # What has been applied is remembered by key only while the key is in
    # etcd, so the memory it takes does not grow with every deletion.
    store = FakeStore()
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(store, on_sandbox_delete=on_sandbox_delete)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_sandbox_put("i1", "team"), _sandbox_put("i2", "team", revision=7))
    await _until(lambda: len(deleted) == 2)
    stream.push(WatchDeleted(key=_inst_key("i1"), mod_revision=8, revision=8))
    stream.push(_sandbox_put("i1", "team", revision=9))  # Written again after it expired.
    await _until(lambda: len(deleted) == 3)

    # A departure this process did not see is learned from the next snapshot:
    # the stream died, and etcd no longer lists i2.
    store.records = []
    store.revision = 10
    stream.fail(EtcdWatchClosed("etcd ended the watch stream"))
    stream = await _bring_ready(subscription, store, count=2)
    stream.push(_sandbox_put("i2", "team", revision=11))
    await _until(lambda: len(deleted) == 4)


async def test_a_sandbox_record_followed_by_a_user_record_revokes_the_account(
    make_subscription: Any,
) -> None:
    store = FakeStore()
    revoked, on_revoke = _recorder()
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(store, on_revoke=on_revoke, on_sandbox_delete=on_sandbox_delete)
    await subscription.start()
    stream = await _bring_ready(subscription, store)

    stream.push(_sandbox_put("i1", "team"), _put(revision=7))
    await _until(lambda: revoked)

    assert subscription.is_revoked(ALICE)
    assert len(deleted) == 1
    assert revoked[0].scope is DeletionScope.USER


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


async def test_restart_waits_for_the_stopping_subscription_to_exit(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.02)
    entered, release = asyncio.Event(), asyncio.Event()

    class SlowExitStore(FakeStore):
        async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
            if not entered.is_set():
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    await release.wait()
                    raise
            return await super().snapshot(prefix)

    store = SlowExitStore()
    subscription = make_subscription(store)
    await subscription.start()
    try:
        await asyncio.wait_for(entered.wait(), 1)
        owner = subscription._task
        assert owner is not None
        await subscription.stop()
        assert subscription.state is SubscriptionState.PAUSED
        assert subscription.reason == "stopped"
        await subscription.start()
        assert subscription._task is owner and not owner.done()
    finally:
        release.set()

    await asyncio.wait({owner}, timeout=1)
    assert owner.cancelled()
    assert subscription._task is None
    assert subscription.reason == "stopped"
    await subscription.start()
    await _bring_ready(subscription, store)
    assert subscription.epoch == 2


async def _hold_past_cancel(release: asyncio.Event) -> None:
    try:
        await release.wait()
    except asyncio.CancelledError:
        await release.wait()


async def _clean_up_workers(workers: Sequence[asyncio.Task[None]]) -> None:
    for task in workers:
        task.cancel()
    await asyncio.gather(*workers, return_exceptions=True)


async def test_late_watch_callback_cannot_apply_old_queue_or_hide_a_new_stall(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.02)
    now = 0.0
    store = FakeStore()
    release_old, release_new = asyncio.Event(), asyncio.Event()
    new_entered = asyncio.Event()
    revoked: list[str] = []

    async def revoke(mark: DeletionMark) -> None:
        revoked.append(mark.user_id)
        await _hold_past_cancel(release_old)

    async def delete(mark: DeletionMark) -> None:
        new_entered.set()
        await release_new.wait()

    states, observe = _states()
    subscription = make_subscription(
        store, clock=lambda: now, on_revoke=revoke, on_sandbox_delete=delete, on_state_change=observe,
    )
    await subscription.start()
    first = await _bring_ready(subscription, store)
    workers = _round_tasks()
    try:
        first.push(_put(), _put("bob", BOB, revision=7))
        await _until(lambda: revoked and first._items.empty())
        await subscription.stop()
        await _until(lambda: first.closed and subscription._task is None)
        assert any(not task.done() for task in workers)

        store.revision = 8
        await subscription.start()
        second = await _bring_ready(subscription, store, 2)
        second.push(_sandbox_put("new", "team", revision=9))
        await asyncio.wait_for(new_entered.wait(), 1)
        release_old.set()
        _, pending = await asyncio.wait(workers, timeout=0.5)
        assert revoked == [ALICE]
        assert not subscription.is_revoked(BOB)
        assert subscription.applied_revision == 9
        assert not pending

        # Only the original arrival is old enough to time out. The stream is alive.
        now = 1.0
        second.push(WatchProgress(revision=10))
        await _until(lambda: second._items.empty())
        now = 2.0
        await _until(lambda: any(epoch == 2 and "waited" in reason for _, epoch, reason in states))
    finally:
        release_old.set()
        release_new.set()
        await _clean_up_workers(workers)


@pytest.mark.parametrize("late_error", [False, True])
async def test_late_snapshot_callback_cannot_resume_after_automatic_reconnect(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, late_error: bool,
) -> None:
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.02)
    now = 0.0
    release = asyncio.Event()
    sandbox = (_inst_key("i1"), _mark_value(scope="sandbox", agent_type="team"), 3)
    store = FakeStore(records=[sandbox, (_user_key(BOB), _mark_value(BOB, "bob"), 4)])
    deleted: list[bytes] = []

    async def delete(mark: DeletionMark) -> None:
        deleted.append(mark.key)
        await _hold_past_cancel(release)
        if late_error:
            raise EtcdError("late callback failure")

    subscription = make_subscription(store, clock=lambda: now, on_sandbox_delete=delete)
    await subscription.start()
    await _until(lambda: deleted)
    workers = _round_tasks()
    try:
        store.records = [sandbox]
        store.revision = 8
        now = 2.0  # The watchdog ends the first round while the snapshot is being applied.
        await _bring_ready(subscription, store, 2)
        assert store.streams[0].closed
        assert any(not task.done() for task in workers)
        release.set()
        _, pending = await asyncio.wait(workers, timeout=0.5)
        assert not subscription.is_revoked(BOB)
        assert deleted == [_inst_key("i1")]
        assert subscription.is_ready and subscription.epoch == 2
        assert not pending
        if late_error:
            assert "agentos-revocation-apply failed during shutdown: EtcdError" in caplog.text
    finally:
        release.set()
        await _clean_up_workers(workers)


async def test_late_reader_stops_after_the_first_message_returned_after_cancel(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.02)
    release = asyncio.Event()
    pulled_again = asyncio.Event()
    messages = FakeStream.messages
    store = FakeStore()

    async def late_messages(stream: FakeStream) -> AsyncIterator[WatchMessage]:
        try:
            async for item in messages(stream):
                yield item
        except asyncio.CancelledError:
            await release.wait()
            yield WatchProgress(revision=42)
            pulled_again.set()

    monkeypatch.setattr(FakeStream, "messages", late_messages)
    subscription = make_subscription(store)
    await subscription.start()
    first = await _bring_ready(subscription, store)
    workers = _round_tasks()
    try:
        await subscription.stop()
        await _until(lambda: first.closed and subscription._task is None)
        assert any(not task.done() for task in workers)
        monkeypatch.setattr(FakeStream, "messages", messages)
        await subscription.start()
        await _bring_ready(subscription, store, 2)
        release.set()
        _, pending = await asyncio.wait(workers, timeout=0.5)
        assert not pending
        assert not pulled_again.is_set()
        assert subscription.applied_revision == store.revision
    finally:
        release.set()
        await _clean_up_workers(workers)


@pytest.mark.parametrize("phase", ["snapshot", "snapshot_error", "open_watch"])
async def test_stop_wins_when_store_swallows_cancellation(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch, phase: str,
) -> None:
    entered = asyncio.Event()

    async def wait_for_stop() -> None:
        entered.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            if phase == "snapshot_error":
                raise EtcdError("late failure") from None

    class SlowStore(FakeStore):
        async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
            if phase != "open_watch" and not entered.is_set():
                await wait_for_stop()
            return await super().snapshot(prefix)

    async def open_stream(stream: FakeStream) -> FakeStream:
        await wait_for_stop()
        return stream

    if phase == "open_watch":
        monkeypatch.setattr(FakeStream, "__aenter__", open_stream)
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.1)
    store = SlowStore(notifications=[_mark_value()])
    subscription = make_subscription(store)
    await subscription.start()
    await asyncio.wait_for(entered.wait(), 1)
    await subscription.stop()

    assert not subscription.is_revoked(ALICE)
    assert subscription.epoch == 1
    assert subscription.reason == "stopped"
    assert subscription._task is None
    if phase == "open_watch":
        assert store.streams[0].closed
    else:
        assert not store.streams
        assert subscription.applied_revision == 0


async def test_stop_does_not_retry_when_watch_exit_suppresses_cancellation(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def suppress_cancel(stream: FakeStream, *_exc: object) -> bool:
        stream.closed = True
        return stream is store.streams[0]

    monkeypatch.setattr(FakeStream, "__aexit__", suppress_cancel)
    monkeypatch.setattr(service_module, "_STOP_TIMEOUT_SECONDS", 0.1)
    store = FakeStore()
    subscription = make_subscription(store)
    await subscription.start()
    first = await _bring_ready(subscription, store)
    await subscription.stop()

    assert first.closed
    assert subscription.epoch == 1
    assert subscription._task is None
    assert subscription.reason == "stopped"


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
    stream.push(WatchDeleted(key=_user_key(), mod_revision=6, revision=6))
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

    async def stuck_revoke(mark: DeletionMark) -> None:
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

    async def swallowing_revoke(mark: DeletionMark) -> None:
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
        stream.push(_put(revision=revision))
        await _until(lambda: subscription.applied_revision == revision)

    await asyncio.sleep(0.3)  # Several ticks of the watchdog pass.
    assert subscription.is_ready  # Busy, not stalled.


async def test_a_snapshot_of_many_records_does_not_look_stalled_once_it_is_applied(
    make_subscription: Any,
) -> None:
    # A record's arrival stamp must be spent when the record is applied. Left
    # behind, the stamps of a large snapshot go on counting as messages that
    # wait, and the watchdog pauses the round a while after it became ready.
    count = 20
    store = FakeStore(
        records=[
            (_inst_key(f"i{index}"), _mark_value(scope="sandbox", agent_type="team"), 3 + index)
            for index in range(count)
        ]
    )
    deleted, on_sandbox_delete = _sandbox_recorder()
    subscription = make_subscription(
        store,
        on_sandbox_delete=on_sandbox_delete,
        progress_interval_seconds=0.05,
        progress_timeout_seconds=0.5,
    )
    await subscription.start()
    await _bring_ready(subscription, store)

    await asyncio.sleep(1.2)  # More than twice the timeout.

    assert len(deleted) == count
    assert subscription.is_ready
    assert len(store.streams) == 1  # The watchdog did not end the round.


async def test_reconnects_start_from_the_shortest_delay(
    make_subscription: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FakeStore(snapshot_error=EtcdError("etcd unreachable"))
    subscription = make_subscription(store, reconnect_delays=(0.25, 1.0, 4.0))
    select_delay = subscription._reconnect_delay
    requested: list[tuple[int, float]] = []

    def record_delay(failures: int) -> float:
        requested.append((failures, select_delay(failures)))
        if len(requested) == 4:  # Recover after reaching the last step twice.
            store.snapshot_error = None
        return 0.0  # Skip the wait, not the delay selection.

    monkeypatch.setattr(subscription, "_reconnect_delay", record_delay)
    await subscription.start()
    stream = await _bring_ready(subscription, store)
    assert requested == [(1, 0.25), (2, 1.0), (3, 4.0), (4, 4.0)]

    stream.fail(EtcdWatchClosed("watch ended after serving"))
    await _bring_ready(subscription, store, 2)
    assert requested[4:] == [(0, 0.25)]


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
