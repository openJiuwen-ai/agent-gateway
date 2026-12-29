# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Per-process subscription to the deletion records the management plane publishes.

The management plane decides whether an account is valid. Every deletion it
commits is written under its own key in etcd as a record whose ``scope`` says
whether the user or only a sandbox was deleted; this subscription tells one
Gateway process, without calling the management plane on the request path, which
accounts have been deleted and whether that knowledge is current.

The subscription moves between three states::

    syncing --> ready
       ^          |
       +--------- paused

``syncing`` and ``paused`` close the gate: callers must not admit or dispatch
for accounts the process may have missed. ``ready`` means the process holds
every deletion published up to the revision etcd last confirmed on its watch
stream. Every time the subscription starts over it advances ``epoch``, so a
caller that began work under an earlier epoch can tell that its knowledge is
stale.

A record that does not follow the agreed format is skipped with a warning:
the subscription keeps serving, and the record's deletion is simply not
applied.

Nothing here closes a connection, stops an instance or calls the management
plane. ``on_revoke`` (a deleted user) and ``on_sandbox_delete`` (a deleted
sandbox) are where a caller adds that; this class only sequences them.
The gate never depends on a caller's callback returning: one that stops making
progress closes the gate, and ``stop`` closes it before anything else.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from enum import StrEnum
import logging
import time
from typing import Any, Protocol

from agent_gateway.common.etcd.client import EtcdError, EtcdRangeResult
from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.event import (
    DELETION_PREFIX,
    MARK_LEASE_SECONDS,
    DeletionMark,
    DeletionMarkError,
    is_deletion_key,
    parse_deletion_mark,
)
from agent_gateway.extensions.agentos.auth_revocation.watch import (
    EtcdWatchClosed,
    EtcdWatchStalled,
    WatchCreated,
    WatchDeleted,
    WatchMessage,
    WatchProgress,
    WatchPut,
)

logger = logging.getLogger(__name__)
_STOP_TIMEOUT_SECONDS = 5.0
_STOPPED = "stopped"


class SubscriptionState(StrEnum):
    """Whether a caller may trust this process's view of account validity."""

    SYNCING = "syncing"
    READY = "ready"
    PAUSED = "paused"


class RevocationWatchStream(Protocol):
    def request_progress(self) -> None: ...

    def messages(self) -> AsyncIterator[WatchMessage]: ...


class RevocationStore(Protocol):
    """The etcd access a subscription needs; ``EtcdRevocationStore`` provides it."""

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult: ...

    def open_watch(
        self, prefix: bytes, *, start_revision: int
    ) -> AbstractAsyncContextManager[RevocationWatchStream]: ...


async def _no_op(mark: DeletionMark) -> None:
    pass


@dataclass
class _Mark:
    first_seen: float
    #: Notification keys still present in etcd, each with the revision it was seen at.
    notifications: dict[bytes, int] = field(default_factory=dict)


class _RevokedAccounts:
    """The accounts known to be revoked, and the references that keep each mark alive.

    A mark is terminal: nothing here makes an account valid again. It is dropped
    only once its notification has left etcd, no handshake or connection refers
    to the account, and the notification lease has certainly run out. Until a
    mark is dropped, ``user_id in accounts`` reports the account revoked.
    """

    def __init__(self, *, retention_seconds: float) -> None:
        self._retention_seconds = float(retention_seconds)
        self._marks: dict[str, _Mark] = {}
        self._references: dict[str, int] = {}

    def __contains__(self, user_id: object) -> bool:
        return user_id in self._marks

    def revoke(self, deletion: DeletionMark, now: float) -> bool:
        """Record *deletion*; return ``True`` only the first time its account is marked."""
        mark = self._marks.get(deletion.user_id)
        created = mark is None
        if created:
            mark = _Mark(first_seen=now)
            self._marks[deletion.user_id] = mark
        mark.notifications[deletion.key] = deletion.revision
        return created

    def notification_deleted(self, key: bytes) -> None:
        for mark in self._marks.values():
            mark.notifications.pop(key, None)

    def forget_absent_notifications(
        self, snapshot_revision: int, live_keys: set[bytes], now: float
    ) -> None:
        """Apply what a new snapshot proves: a notification it no longer lists has left etcd.

        A notification recorded after ``snapshot_revision`` belongs to the watch
        that follows the snapshot and is not judged by it.
        """
        for mark in self._marks.values():
            mark.notifications = {
                key: revision
                for key, revision in mark.notifications.items()
                if key in live_keys or revision > snapshot_revision
            }
        self.prune(now)

    def retain(self, user_id: str) -> None:
        """Keep the mark of *user_id* even if its notification expires; pair with ``release``."""
        self._references[user_id] = self._references.get(user_id, 0) + 1

    def release(self, user_id: str, now: float) -> None:
        count = self._references.get(user_id, 0) - 1
        if count > 0:
            self._references[user_id] = count
        else:
            self._references.pop(user_id, None)
        self._prune(user_id, now)

    def prune(self, now: float) -> None:
        for user_id in list(self._marks):
            self._prune(user_id, now)

    def _prune(self, user_id: str, now: float) -> None:
        mark = self._marks.get(user_id)
        if (
            mark is not None
            and not mark.notifications
            and user_id not in self._references
            and now - mark.first_seen >= self._retention_seconds
        ):
            del self._marks[user_id]


@dataclass(frozen=True)
class _StreamEnded:
    error: BaseException


class _ArmBarrier:
    pass


_ARM_BARRIER = _ArmBarrier()


@dataclass
class _WatchRound:
    """One snapshot and its watch. A worker can outlive this round's cleanup deadline."""

    queue: asyncio.Queue[WatchMessage | _StreamEnded | _ArmBarrier] = field(default_factory=asyncio.Queue)
    pending_arrivals: deque[float] = field(default_factory=deque)
    created: asyncio.Event = field(default_factory=asyncio.Event)
    barrier_passed: asyncio.Event = field(default_factory=asyncio.Event)
    barrier_armed: bool = False
    watch_id: int | None = None
    last_verified_at: float = 0.0
    last_progress_request: float = 0.0
    served: bool = False
    ended: bool = False


class RevocationSubscription:
    """Follow the deletion records and keep a current set of revoked accounts.

    Each round reads a linearizable snapshot, applies the records it still
    holds, then watches from the next revision. The gate only opens after etcd
    has confirmed the watch and answered a progress request made after the
    snapshot, so every deletion published before that moment is already
    applied. A watch that ends, is canceled, is compacted, stays silent for
    ``progress_timeout_seconds`` or stops getting its messages applied pauses
    the subscription, which closes the gate, and a new round starts after a
    reconnect delay. A record that cannot be parsed is not one of those: it is
    skipped with a warning and the subscription goes on.

    A ``user`` record marks its account revoked once and calls ``on_revoke``
    that once. A ``sandbox`` record leaves the account alone and calls
    ``on_sandbox_delete`` once per record, so a record read again after a
    reconnect does not stop the same sandbox again.
    """

    def __init__(
        self,
        *,
        store: RevocationStore,
        on_revoke: Callable[[DeletionMark], Awaitable[None]] | None = None,
        on_sandbox_delete: Callable[[DeletionMark], Awaitable[None]] | None = None,
        on_state_change: Callable[[SubscriptionState, int, str], Any] | None = None,
        progress_interval_seconds: float = 5.0,
        progress_timeout_seconds: float = 15.0,
        reconnect_delays: Sequence[float] = (0.5, 1.0, 2.0, 5.0, 10.0),
        mark_retention_seconds: float = MARK_LEASE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 0 < progress_interval_seconds < progress_timeout_seconds:
            raise ValueError("progress interval must be positive and shorter than the timeout")
        if not reconnect_delays:
            raise ValueError("reconnect delays must not be empty")
        # Records are watched by prefix, so a key that merely starts with the
        # deletion prefix can also arrive; ``_apply`` leaves those alone.
        self._prefix = DELETION_PREFIX
        self._store = store
        self._on_revoke = on_revoke or _no_op
        self._on_sandbox_delete = on_sandbox_delete or _no_op
        self._on_state_change = on_state_change
        self._progress_interval_seconds = float(progress_interval_seconds)
        self._progress_timeout_seconds = float(progress_timeout_seconds)
        self._tick_seconds = min(0.5, self._progress_interval_seconds / 4)
        self._reconnect_delays = [float(delay) for delay in reconnect_delays]
        self._clock = clock
        self._accounts = _RevokedAccounts(retention_seconds=mark_retention_seconds)
        # The revision at which each ``sandbox`` record was applied in this
        # process, by the record's key. It starts over with the process; the
        # record's short lease bounds how long a restarted process can still
        # read it.
        self._applied_sandbox: dict[bytes, int] = {}

        self._state = SubscriptionState.PAUSED
        self._reason = "not started"
        self._epoch = 0
        self._applied_revision = 0
        self._unready_since: float | None = clock()
        self._ready = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._observers: set[asyncio.Future[Any]] = set()

    @property
    def state(self) -> SubscriptionState:
        return self._state

    @property
    def reason(self) -> str:
        """Why the subscription entered its current state."""
        return self._reason

    @property
    def epoch(self) -> int:
        """Number of subscription rounds started so far; it changes whenever the view is rebuilt."""
        return self._epoch

    @property
    def is_ready(self) -> bool:
        """``True`` only while this process's view of account validity is current."""
        return self._state is SubscriptionState.READY

    @property
    def applied_revision(self) -> int:
        """etcd revision up to which the current round has processed notifications."""
        return self._applied_revision

    @property
    def unready_since(self) -> float | None:
        """Clock reading when the gate last closed; ``None`` while the subscription is ready."""
        return self._unready_since

    def is_revoked(self, user_id: str) -> bool:
        """Whether *user_id* is known to be revoked. Never true for a valid account."""
        return _canonical_user_id(user_id) in self._accounts

    def retain_user(self, user_id: str) -> None:
        """Keep the revocation mark of *user_id* until ``release_user`` is called as often.

        A handshake or connection that starts before a revocation is published
        holds a reference, so the mark cannot be dropped underneath it.
        """
        self._accounts.retain(_canonical_user_id(user_id))

    def release_user(self, user_id: str) -> None:
        """Give up a reference taken by ``retain_user``."""
        self._accounts.release(_canonical_user_id(user_id), self._clock())

    async def start(self) -> None:
        """Begin subscribing in the background; the gate stays closed until the first round completes."""
        # Only one main task may publish subscription state.
        if self._task is not None and not self._task.done():
            return
        self._stopping = False
        self._task = asyncio.create_task(self._run(), name="agentos-auth-revocation")

    async def stop(self) -> None:
        """End the subscription and close the gate. Safe to call more than once."""
        task = self._task
        if task is None:
            return
        self._stopping = True
        task.cancel()
        # The gate closes here, not when the background task gets to it: a
        # caller's callback that ignores cancellation can keep that task running.
        self._enter(SubscriptionState.PAUSED, _STOPPED)
        done, lingering = await asyncio.wait({task}, timeout=_STOP_TIMEOUT_SECONDS)
        if not lingering:
            # A task cancelled before it first ran never clears the slot itself.
            if self._task is task:
                self._task = None
            return
        # A store may ignore cancellation. Report it instead of holding up
        # shutdown; the main task must exit before another one can start.
        # The round's own cleanup may have set another paused reason while this
        # stop was waiting; the caller learns why it stopped from this reason.
        self._enter(SubscriptionState.PAUSED, _STOPPED)
        logger.warning("[Revocation] subscription did not stop within %gs", _STOP_TIMEOUT_SECONDS)

    async def wait_until_ready(self, timeout: float | None = None) -> bool:
        """Wait for the gate to open; ``False`` when *timeout* passes first."""
        try:
            async with asyncio.timeout(timeout):
                # A wakeup can outlive the state that caused it, so recheck.
                while not self.is_ready:
                    await self._ready.wait()
        except TimeoutError:
            return False
        return True

    async def _run(self) -> None:
        failures = 0
        try:
            while True:
                self._epoch += 1
                watch = _WatchRound()
                self._enter(SubscriptionState.SYNCING, "subscribing")
                try:
                    await self._subscribe(watch)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - every failure pauses, none stops the loop
                    if self._stopping:
                        raise asyncio.CancelledError from exc
                    self._enter(SubscriptionState.PAUSED, _describe(exc))
                if self._stopping:  # The watch context manager may have suppressed cancellation.
                    return
                failures = 0 if watch.served else failures + 1
                await asyncio.sleep(self._reconnect_delay(failures))
        finally:
            # Only the owner may clear the slot and publish the final state.
            if self._task is asyncio.current_task():
                self._task = None
                self._enter(SubscriptionState.PAUSED, _STOPPED)

    def _reconnect_delay(self, failures: int) -> float:
        """A served round and the first failed round both use the first delay."""
        step = min(max(1, failures), len(self._reconnect_delays))
        return self._reconnect_delays[step - 1]

    def _check_active(self, watch: _WatchRound) -> None:
        # stop() closes the gate immediately; ended stays true even after a restart.
        if self._stopping or watch.ended:
            raise asyncio.CancelledError

    async def _subscribe(self, watch: _WatchRound) -> None:
        """One round: snapshot, watch from the next revision, confirm, then serve until something fails."""
        snapshot = await self._store.snapshot(self._prefix)
        self._check_active(watch)
        snapshot_revision = int(snapshot.revision or 0)
        if snapshot_revision <= 0:
            raise EtcdError("etcd snapshot did not report a revision")
        self._applied_revision = snapshot_revision
        watch.last_verified_at = watch.last_progress_request = self._clock()
        live_keys = {kv.key for kv in snapshot.kvs}
        self._accounts.forget_absent_notifications(
            snapshot_revision, live_keys, self._clock()
        )
        # Likewise for the ``sandbox`` records: one the snapshot no longer
        # lists has left etcd and cannot be read again.
        self._applied_sandbox = {
            key: revision
            for key, revision in self._applied_sandbox.items()
            if key in live_keys or revision > snapshot_revision
        }
        log_agentos(
            logger,
            logging.INFO,
            "revocation.snapshot",
            epoch=self._epoch,
            revision=snapshot_revision,
            records=len(snapshot.kvs),
        )

        # The watchdog times this snapshot-application step like every other:
        # an ``on_revoke`` that never returns here must not park the
        # subscription in ``syncing`` forever. (PR1 had no worker to see it.)
        async with self._store.open_watch(
            self._prefix, start_revision=snapshot_revision + 1
        ) as stream:
            self._check_active(watch)
            applier = asyncio.create_task(
                self._apply_snapshot_then_loop(snapshot.kvs, stream, watch),
                name="agentos-revocation-apply",
            )
            reader = asyncio.create_task(self._read_loop(stream, watch), name="agentos-revocation-read")
            watchdog = asyncio.create_task(self._watch_loop(stream, watch), name="agentos-revocation-liveness")
            workers = (applier, reader, watchdog)
            try:
                # The watchdog times each of these steps; none of them has a timeout of its own.
                await self._race(workers, watch.created.wait())
                await self._race(workers, self._pass_barrier(watch))
                self._check_active(watch)
                self._enter(SubscriptionState.READY, "watch confirmed")
                watch.served = True
                await self._race(workers, asyncio.get_running_loop().create_future())
            finally:
                # Close the gate before the cleanup that follows: a callback
                # that swallows cancellation must not keep the round's READY
                # state in place while its stream is already dead.
                watch.ended = True
                self._enter(SubscriptionState.PAUSED, "round ended")
                await self._end_workers(workers)

    async def _end_workers(self, workers: Sequence[asyncio.Task[None]]) -> None:
        """Cancel and collect the round's workers within a bounded wait."""
        for worker in workers:
            if not worker.done():
                worker.add_done_callback(_collect_cancelled_worker)
            worker.cancel()
        done, lingering = await asyncio.wait(set(workers), timeout=_STOP_TIMEOUT_SECONDS)
        if lingering:
            logger.warning(
                "[Revocation] %d worker(s) did not stop within %gs",
                len(lingering), _STOP_TIMEOUT_SECONDS,
            )

    async def _apply_snapshot_then_loop(
        self, snapshot: Sequence[Any], stream: RevocationWatchStream, watch: _WatchRound
    ) -> None:
        """Apply the snapshot's marks, then keep applying messages in stream order."""
        # Arrival stamps make the watchdog's message-timeout check cover this
        # phase too: the snapshot's records count as the first arrivals, and
        # each one is spent as it is applied. One left behind would go on
        # counting as a message that waits, and a snapshot of many records
        # would look stalled long after it was applied.
        self._check_active(watch)
        watch.pending_arrivals.extend([self._clock()] * len(snapshot))
        for kv in snapshot:
            await self._apply(kv.key, kv.value, kv.mod_revision)
            self._check_active(watch)
            self._applied_revision = max(self._applied_revision, kv.mod_revision)
            watch.pending_arrivals.popleft()
        await self._apply_loop(stream, watch)

    async def _race(self, workers: Sequence[asyncio.Task[None]], step: Awaitable[Any]) -> Any:
        """Await *step* while the round's *workers* run; the first failure among them wins.

        Progress checks and event application are separate workers on purpose, so
        a slow ``on_revoke`` cannot delay the detection of a silent stream.
        """
        side = asyncio.ensure_future(step)
        pending = set(workers)
        try:
            while True:
                done, waiting = await asyncio.wait({*pending, side}, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if task is not side and not task.cancelled():
                        error = task.exception()
                        if error is not None:
                            raise error
                if side in done:
                    return side.result()
                pending = waiting - {side}
                if not pending:
                    raise EtcdError("the watch pipeline stopped")
        finally:
            if not side.done():
                side.cancel()
            await asyncio.gather(side, return_exceptions=True)

    async def _pass_barrier(self, watch: _WatchRound) -> None:
        """Request progress and return once it has been applied.

        The request is issued by the applier, in stream order after every
        message received before it, so the progress notification that follows
        reports a revision etcd had already reached when the request was made.
        """
        await watch.queue.put(_ARM_BARRIER)
        await watch.barrier_passed.wait()

    async def _read_loop(
        self, stream: RevocationWatchStream, watch: _WatchRound
    ) -> None:
        """Move messages from the stream to the queue and stamp each as evidence of life.

        The loop does no application work, so a slow ``on_revoke`` can neither
        delay the stamps nor be mistaken for a silent stream.
        """
        self._check_active(watch)
        try:
            async for message in stream.messages():
                self._check_active(watch)
                # A message proves the stream is alive as soon as it arrives,
                # whether or not the applier has got to it yet.
                now = self._clock()
                watch.last_verified_at = now
                watch.pending_arrivals.append(now)
                await watch.queue.put(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported to the applier, which ends the round
            ended = _StreamEnded(exc)
        else:
            ended = _StreamEnded(EtcdWatchClosed("etcd ended the watch stream"))
        self._check_active(watch)
        await watch.queue.put(ended)

    async def _apply_loop(self, stream: RevocationWatchStream, watch: _WatchRound) -> None:
        """Apply messages in stream order; a failure here ends the round."""
        # A plain wait: on Python 3.11 ``asyncio.wait_for`` can return a result
        # instead of raising when the task is cancelled at the same instant, and
        # a worker that misses its cancellation keeps the round from ending.
        while True:
            item = await watch.queue.get()
            self._check_active(watch)
            if isinstance(item, _StreamEnded):
                raise item.error
            if isinstance(item, _ArmBarrier):
                stream.request_progress()
                watch.barrier_armed = True
                continue
            if isinstance(item, WatchCreated):
                watch.watch_id = item.watch_id
                watch.created.set()
            elif isinstance(item, WatchProgress):
                self._applied_revision = max(self._applied_revision, item.revision)
                if watch.barrier_armed:
                    watch.barrier_armed = False
                    watch.barrier_passed.set()
            elif isinstance(item, WatchPut):
                self._applied_revision = max(self._applied_revision, item.revision)
                await self._apply(item.key, item.value, item.mod_revision)
                self._check_active(watch)
            elif isinstance(item, WatchDeleted):
                # The record was cleaned up; the account stays revoked.
                self._applied_revision = max(self._applied_revision, item.revision)
                self._accounts.notification_deleted(item.key)
                self._applied_sandbox.pop(item.key, None)
            watch.pending_arrivals.popleft()

    async def _watch_loop(self, stream: RevocationWatchStream, watch: _WatchRound) -> None:
        """Ask for progress at a fixed interval; fail when the stream stays silent or its messages pile up.

        Silence is measured from the last message etcd sent, every one of which
        carries an etcd revision, so an idle stream and a stalled one are told
        apart without scanning anything. The clock is monotonic and the loop
        needs no traffic to run.

        This is the only place that times the round. Event application may be
        busy in ``on_revoke`` and the gate may be waiting on progress; a
        silent stream must be noticed whatever they are doing.
        """
        while True:
            self._check_active(watch)
            now = self._clock()
            self._accounts.prune(now)
            silent_for = now - watch.last_verified_at
            if silent_for > self._progress_timeout_seconds:
                if watch.watch_id is None:
                    raise EtcdWatchStalled(f"etcd did not confirm the watch within {silent_for:.1f}s")
                raise EtcdWatchStalled(
                    f"no verifiable progress on the watch stream for {silent_for:.1f}s"
                )
            if watch.pending_arrivals:
                waiting = watch.pending_arrivals[0]
                if now - waiting > self._progress_timeout_seconds:
                    # The stream is alive, but ``on_revoke`` has stopped returning:
                    # the accounts named by the messages behind it are still served.
                    raise EtcdWatchStalled(
                        f"watch messages have waited {now - waiting:.1f}s to be applied"
                    )
            # etcd answers a progress request only for a watcher it has created.
            due = now - watch.last_progress_request >= self._progress_interval_seconds
            if watch.watch_id is not None and due:
                watch.last_progress_request = now
                stream.request_progress()
            await asyncio.sleep(self._tick_seconds)

    async def _apply(self, key: bytes, value: bytes, revision: int) -> None:
        if not is_deletion_key(key):
            return  # Another key that merely shares the watched prefix.
        try:
            mark = parse_deletion_mark(key, value, revision=revision)
        except DeletionMarkError as exc:
            # Unapplied, and the subscription keeps serving: one record the
            # management plane wrote wrong must not stop every other deletion.
            log_agentos(
                logger,
                logging.WARNING,
                "revocation.record_skipped",
                epoch=self._epoch,
                reason=str(exc),
                revision=revision,
            )
            return
        if mark.deletes_user:
            await self._apply_user(mark)
        else:
            await self._apply_sandbox(mark)

    async def _apply_user(self, mark: DeletionMark) -> None:
        if not self._accounts.revoke(mark, self._clock()):
            return  # Published again; the account is already revoked.
        log_agentos(
            logger,
            logging.WARNING,
            "revocation.applied",
            epoch=self._epoch,
            username=mark.username,
            user_id=mark.user_id,
            revision=mark.revision,
        )
        await self._on_revoke(mark)

    async def _apply_sandbox(self, mark: DeletionMark) -> None:
        # Every record keeps its own key, so the same key at the same revision
        # is the same record read again, not a new deletion.
        if self._applied_sandbox.get(mark.key) == mark.revision:
            return
        self._applied_sandbox[mark.key] = mark.revision
        log_agentos(
            logger,
            logging.WARNING,
            "revocation.sandbox_deletion_applied",
            epoch=self._epoch,
            username=mark.username,
            user_id=mark.user_id,
            agent_type=mark.agent_type,
            revision=mark.revision,
        )
        await self._on_sandbox_delete(mark)

    def _enter(self, state: SubscriptionState, reason: str) -> None:
        """Move to *state* for *reason*; entering the same state for the same reason changes nothing.

        The move is synchronous, so no other task ever sees half of it and no
        callback can interrupt it.
        """
        if state is self._state and reason == self._reason:
            return
        self._state = state
        self._reason = reason
        if state is SubscriptionState.READY:
            self._ready.set()
            self._unready_since = None
        else:
            self._ready.clear()
            if self._unready_since is None:
                self._unready_since = self._clock()
        level = logging.INFO if state is SubscriptionState.READY else logging.WARNING
        log_agentos(
            logger,
            level,
            f"revocation.{state.value}",
            epoch=self._epoch,
            reason=reason,
            revision=self._applied_revision,
        )
        self._notify(state, reason)

    def _notify(self, state: SubscriptionState, reason: str) -> None:
        """Tell ``on_state_change``; an observer can neither fail nor hold up the subscription."""
        if self._on_state_change is None:
            return
        try:
            notified = self._on_state_change(state, self._epoch, reason)
        except Exception:  # noqa: BLE001 - an observer must not stop the subscription
            logger.exception("[Revocation] state change observer failed")
            return
        if asyncio.iscoroutine(notified) or isinstance(notified, asyncio.Future):
            # The subscription may be closing its gate here. An observer that
            # takes its time must not keep the gate open, nor ``stop`` waiting.
            observer = asyncio.ensure_future(notified)
            self._observers.add(observer)
            observer.add_done_callback(self._observer_done)

    def _observer_done(self, observer: asyncio.Future[Any]) -> None:
        self._observers.discard(observer)
        if not observer.cancelled() and observer.exception() is not None:
            logger.error("[Revocation] state change observer failed", exc_info=observer.exception())


def _collect_cancelled_worker(worker: asyncio.Task[None]) -> None:
    """A callback may fail after the round has stopped waiting for it."""
    if not worker.cancelled() and (error := worker.exception()) is not None:
        logger.warning("[Revocation] %s failed during shutdown: %s", worker.get_name(), type(error).__name__)


def _describe(error: BaseException) -> str:
    return f"{type(error).__name__}: {error}"[:200]


def _canonical_user_id(user_id: str) -> str:
    """Marks store their UUID lower-cased; every lookup uses the same form.

    A caller that passes the id in any other case would otherwise miss the
    mark (``is_revoked`` false for a deleted account) or leak a reference
    (``retain`` one case, ``release`` the other).
    """
    return str(user_id).strip().lower()


__all__ = [
    "RevocationStore",
    "RevocationSubscription",
    "RevocationWatchStream",
    "SubscriptionState",
]
