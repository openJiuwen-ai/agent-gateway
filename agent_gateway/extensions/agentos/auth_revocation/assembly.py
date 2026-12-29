# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Bring the subscription and everything that acts on its records together.

Each part exists on its own: the subscription reads deletion records, the
entries refuse a revoked account, and three executors close its connections,
delete its cron jobs and stop its instances. Nothing connects them until
:func:`assemble_revocation` does, and it does so for one kind of deployment
only: the AgentOS appliance runtime, which is where accounts are deleted
through etcd. Other deployments get ``None`` and behave as before.

:class:`RevocationRuntime` owns what was assembled. ``start`` begins the
subscription and waits for its first complete view, so that nothing is
served before the process knows which accounts are already deleted. ``stop``
ends the subscription first, so that no cleanup is scheduled after it, then
waits for the cleanup in flight, for a bounded time, and releases the rest.

A pause of the subscription is tolerated for :data:`PAUSE_TOLERANCE_SECONDS`.
Past it the process no longer knows which accounts are deleted, so it stops
serving: every connection the entries registered is closed with 1013, and
the entries answer 503 until the subscription is ready again.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.common.cron_settings import load_cron_store_settings
from agent_gateway.common.etcd.client import EtcdRangeResult
from agent_gateway.enterprise import is_enterprise
from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.close import (
    ConnectionCloser,
    close_all_connections,
)
from agent_gateway.extensions.agentos.auth_revocation.connections import ConnectionIndex
from agent_gateway.extensions.agentos.auth_revocation.cron_cleanup import CronCleaner
from agent_gateway.extensions.agentos.auth_revocation.event import DeletionMark
from agent_gateway.extensions.agentos.auth_revocation.instance_stop import (
    InstanceStopDispatcher,
    InstanceStopHandler,
)
from agent_gateway.extensions.agentos.auth_revocation.service import (
    RevocationStore,
    RevocationSubscription,
    SubscriptionState,
)
from agent_gateway.extensions.agentos.auth_revocation.watch import EtcdRevocationStore, EtcdWatchStream

#: How long startup waits for the first complete view of the deletion records.
#: The subscription keeps retrying on its own; this only bounds how long the
#: rest of startup waits for it.
STARTUP_READY_TIMEOUT_SECONDS = 30.0

#: How long shutdown waits for the cleanup in flight. What is still running
#: after that is released: a delete that hangs does not keep the process up.
SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 5.0

#: How long the subscription may stay paused before the process stops serving.
#: A brief pause (a reconnect) is over long before this. Past it the process
#: has not seen the deletions of that time, so its view is not served on.
PAUSE_TOLERANCE_SECONDS = 30.0

logger = logging.getLogger(__name__)


class _RuntimeStore:
    """One snapshot client across reconnects, retired only at runtime shutdown."""

    def __init__(self, endpoints: list[str]) -> None:
        self._store = EtcdRevocationStore(endpoints=endpoints)
        self.stopping = False
        self._closing: asyncio.Task[None] | None = None

    def _check_running(self) -> None:
        # A subscription can outlive its bounded stop. Another range read
        # would lazily reopen the HTTP client after it had been closed.
        if self.stopping:
            raise asyncio.CancelledError

    async def snapshot(self, prefix: bytes) -> EtcdRangeResult:
        self._check_running()
        result = await self._store.snapshot(prefix)
        self._check_running()
        return result

    def open_watch(self, prefix: bytes, *, start_revision: int) -> EtcdWatchStream:
        self._check_running()
        return self._store.open_watch(prefix, start_revision=start_revision)

    async def aclose(self) -> None:
        if self._closing is None:
            self._closing = asyncio.create_task(self._close(), name="agentos-revocation-store-close")
        # Cancelling one waiter must not interrupt the shared close.
        _, pending = await asyncio.wait({self._closing}, timeout=SHUTDOWN_DRAIN_TIMEOUT_SECONDS)
        if pending:
            log_agentos(
                logger, logging.WARNING, "revocation.store_close_timeout",
                timeout_seconds=SHUTDOWN_DRAIN_TIMEOUT_SECONDS,
            )

    async def _close(self) -> None:
        try:
            await self._store.aclose()
        except Exception as exc:
            log_agentos(logger, logging.ERROR, "revocation.store_close_failed", error=type(exc).__name__)


class RevocationRuntime:
    """Own the subscription and its executors, borrowing any caller-supplied store."""

    def __init__(
        self,
        *,
        store: RevocationStore,
        agent_client: Any,
        cron_controller: Any,
    ) -> None:
        self._owned_store: _RuntimeStore | None = None
        self._cron_cleaner = CronCleaner(cron_controller)
        self._instance_stopper = InstanceStopDispatcher(InstanceStopHandler(agent_client))
        self._subscription = RevocationSubscription(
            store=store,
            on_revoke=self._on_revoke,
            on_sandbox_delete=self._on_sandbox_delete,
            on_state_change=self._on_state_change,
        )
        self._index: ConnectionIndex[Any] = ConnectionIndex(self._subscription)
        self._connection_closer = ConnectionCloser(self._index)
        self._pause_timer: asyncio.TimerHandle | None = None
        self._pause_reason = ""  # Why the pause began; a retry in between must not blur it.
        self._closing_for_pause: asyncio.Task[None] | None = None
        self._serving = False  # Set by ``start``; the first round is not a pause.

    @classmethod
    def _from_endpoints(
        cls, *, endpoints: list[str], agent_client: Any, cron_controller: Any,
    ) -> RevocationRuntime:
        store = _RuntimeStore(endpoints)
        runtime = cls(store=store, agent_client=agent_client, cron_controller=cron_controller)
        runtime._owned_store = store
        return runtime

    @property
    def gate(self) -> ConnectionIndex[Any]:
        """What the entries register connections with and check accounts against."""
        return self._index

    @property
    def subscription(self) -> RevocationSubscription:
        return self._subscription

    async def start(self) -> None:
        """Start the subscription and wait until its first round has completed.

        Raises ``RuntimeError`` when the first round has not completed within
        :data:`STARTUP_READY_TIMEOUT_SECONDS`. The process then does not
        start: it would serve requests without knowing which accounts are
        deleted. The first round is not a pause: the clock of a pause is
        armed only once the process has served, so a startup timeout never
        doubles as a pause that has run out. A stopped factory runtime must
        be assembled again; restarting it raises ``asyncio.InvalidStateError``.
        """
        if self._owned_store is not None and self._owned_store.stopping:
            raise asyncio.InvalidStateError("revocation runtime has stopped")
        try:
            await self._subscription.start()
            ready = await self._subscription.wait_until_ready(STARTUP_READY_TIMEOUT_SECONDS)
        except (Exception, asyncio.CancelledError):
            if self._owned_store is not None:
                await self._rollback_start()
            raise
        if not ready:
            reason = self._subscription.reason
            log_agentos(
                logger, logging.ERROR, "revocation.start_timeout",
                timeout_seconds=STARTUP_READY_TIMEOUT_SECONDS, reason=reason,
            )
            if self._owned_store is None:
                await self.stop()
            else:
                await self._rollback_start()
            raise RuntimeError(f"revocation subscription is not ready: {reason}")
        self._serving = True  # From here on a round that fails is a pause of a serving process.
        log_agentos(logger, logging.INFO, "revocation.ready")

    async def _rollback_start(self) -> None:
        try:
            await self.stop()
        except Exception:
            logger.exception("[Revocation] startup rollback failed")

    async def stop(self) -> None:
        """End the subscription, wait for the cleanup in flight, then release the rest.

        Safe to call more than once. The subscription goes first, so that it
        schedules no cleanup after this point, and the clock of a pause is
        disarmed before anything is awaited: a pause that outlasts its
        tolerance does not stop serving on the way out. The marks it holds
        stay in effect, and the cleanup already scheduled still runs.

        The executors cancel unfinished work after the drain timeout. The
        factory's snapshot store then has a separate wait of at most
        :data:`SHUTDOWN_DRAIN_TIMEOUT_SECONDS`. Injected stores stay open.
        """
        store = self._owned_store
        if store is not None:
            store.stopping = True
        try:
            await self._stop_subscription_and_executors()
        finally:
            if store is not None:
                await store.aclose()

    async def _stop_subscription_and_executors(self) -> None:
        # Ending the subscription notifies a last pause of its own; disarmed
        # here, that notification cannot arm a new clock, and one already
        # running cannot run out while the subscription's stop is awaited.
        self._serving = False
        self._cancel_pause_timer()
        await self._subscription.stop()
        closing_for_pause, self._closing_for_pause = self._closing_for_pause, None
        if closing_for_pause is not None:
            # The entries close their connections themselves when the process stops.
            closing_for_pause.cancel()
        draining = [
            asyncio.ensure_future(executor.drain())
            for executor in (self._connection_closer, self._cron_cleaner)
        ]
        _, waiting = await asyncio.wait(draining, timeout=SHUTDOWN_DRAIN_TIMEOUT_SECONDS)
        if waiting:
            log_agentos(
                logger, logging.WARNING, "revocation.stop_timeout",
                timeout_seconds=SHUTDOWN_DRAIN_TIMEOUT_SECONDS,
            )
        await self._instance_stopper.stop()
        await self._connection_closer.aclose()
        await self._cron_cleaner.aclose()
        # ``aclose`` ended what they were waiting for, so they return now.
        await asyncio.gather(*draining, return_exceptions=True)
        if closing_for_pause is not None:
            await asyncio.gather(closing_for_pause, return_exceptions=True)

    async def _on_revoke(self, mark: DeletionMark) -> None:
        # Each of them only schedules its work, so the record behind this one
        # is not held up by a slow connection, job or instance.
        await self._connection_closer.on_revoke(mark)
        await self._cron_cleaner.on_revoke(mark)
        await self._instance_stopper(mark)

    async def _on_sandbox_delete(self, mark: DeletionMark) -> None:
        await self._instance_stopper(mark)

    def _on_state_change(self, state: SubscriptionState, epoch: int, reason: str) -> None:
        if state is SubscriptionState.READY:
            self._on_ready()
        elif self._serving and self._index.is_available and self._pause_timer is None:
            # The clock of a pause starts when the subscription leaves ``ready``
            # and runs through every later round that fails, until one succeeds.
            # Once it has run out the process is already not serving; nothing
            # is left to arm. A round before ``start`` returns is not a pause:
            # startup itself refuses to serve until the first round completes,
            # so its timeout is the one that should be read (检视意见).
            self._pause_reason = reason
            self._pause_timer = asyncio.get_running_loop().call_later(
                PAUSE_TOLERANCE_SECONDS, self._on_pause_too_long,
            )

    def _on_ready(self) -> None:
        self._cancel_pause_timer()
        if not self._index.is_available:
            self._index.set_available(True)
            log_agentos(logger, logging.INFO, "revocation.available")
        # A round has just completed, so the view is whole again: cron jobs
        # that could not be deleted while the subscription was paused are
        # gone over now rather than after their next retry delay.
        self._cron_cleaner.retry_now()

    def _on_pause_too_long(self) -> None:
        """Stop serving: the entries' gate is closed and every connection is closed with 1013."""
        self._pause_timer = None
        log_agentos(
            logger, logging.ERROR, "revocation.paused_too_long",
            seconds=PAUSE_TOLERANCE_SECONDS, reason=self._pause_reason,
        )
        self._index.set_available(False)
        self._closing_for_pause = asyncio.create_task(
            self._close_for_pause(), name="agentos-revocation-unavailable-close",
        )

    async def _close_for_pause(self) -> None:
        try:
            await close_all_connections(self._index)
        except Exception:
            # Nobody awaits this task for its result; say what went wrong here.
            logger.exception("[Revocation] closing the connections of a paused process failed")

    def _cancel_pause_timer(self) -> None:
        timer, self._pause_timer = self._pause_timer, None
        if timer is not None:
            timer.cancel()


def assemble_revocation(
    *,
    config: dict[str, Any] | None,
    agent_client: Any,
    cron_controller: Any,
) -> RevocationRuntime | None:
    """Assemble the subscription and its executors, where accounts are deleted through etcd.

    That is the AgentOS appliance runtime, and only when it has etcd
    endpoints to read the records from. The endpoints are the ones the cron
    store already uses (``gateway.cron.etcd_endpoints``); no address is added.
    The enterprise edition is left alone even when it runs with that
    profile: nothing of this is assembled for it.

    ``agent_client`` is the router that stops instances; ``cron_controller``
    deletes cron jobs.
    """
    from agent_gateway.common.agentos_runtime import is_agentos_runtime

    if not is_agentos_runtime() or is_enterprise():
        return None
    endpoints = load_cron_store_settings(config).endpoints
    if not endpoints:
        log_agentos(
            logger, logging.WARNING, "revocation.not_assembled",
            reason="no etcd endpoints: deletion records cannot be read",
        )
        return None
    runtime = RevocationRuntime._from_endpoints(
        endpoints=list(endpoints),
        agent_client=agent_client,
        cron_controller=cron_controller,
    )
    log_agentos(logger, logging.INFO, "revocation.assembled", endpoints=len(endpoints))
    return runtime


__all__ = [
    "PAUSE_TOLERANCE_SECONDS",
    "SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
    "STARTUP_READY_TIMEOUT_SECONDS",
    "RevocationRuntime",
    "assemble_revocation",
]
