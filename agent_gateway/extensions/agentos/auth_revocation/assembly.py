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
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agent_gateway.common.cron_settings import load_cron_store_settings
from agent_gateway.enterprise import is_enterprise
from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.close import ConnectionCloser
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
from agent_gateway.extensions.agentos.auth_revocation.watch import EtcdRevocationStore

#: How long startup waits for the first complete view of the deletion records.
#: The subscription keeps retrying on its own; this only bounds how long the
#: rest of startup waits for it.
STARTUP_READY_TIMEOUT_SECONDS = 30.0

#: How long shutdown waits for the cleanup in flight. What is still running
#: after that is released: a delete that hangs does not keep the process up.
SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)


class RevocationRuntime:
    """The subscription of one process, with everything that acts on its records."""

    def __init__(
        self,
        *,
        store: RevocationStore,
        agent_client: Any,
        cron_controller: Any,
    ) -> None:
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
        deleted.
        """
        await self._subscription.start()
        if not await self._subscription.wait_until_ready(STARTUP_READY_TIMEOUT_SECONDS):
            reason = self._subscription.reason
            log_agentos(
                logger, logging.ERROR, "revocation.start_timeout",
                timeout_seconds=STARTUP_READY_TIMEOUT_SECONDS, reason=reason,
            )
            await self.stop()
            raise RuntimeError(f"revocation subscription is not ready: {reason}")
        log_agentos(logger, logging.INFO, "revocation.ready")

    async def stop(self) -> None:
        """End the subscription, wait for the cleanup in flight, then release the rest.

        Safe to call more than once. The subscription goes first, so that it
        schedules no cleanup after this point. The marks it holds stay in
        effect, and the cleanup already scheduled still runs.

        The wait is bounded by :data:`SHUTDOWN_DRAIN_TIMEOUT_SECONDS`. What
        has not finished by then is released: the executors cancel it, and
        its record is read again the next time the process starts.
        """
        await self._subscription.stop()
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
            # A round has just completed, so the view is whole again: cron
            # jobs that could not be deleted while the subscription was
            # paused are gone over now rather than after their next pause.
            self._cron_cleaner.retry_now()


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
    runtime = RevocationRuntime(
        store=EtcdRevocationStore(endpoints=list(endpoints)),
        agent_client=agent_client,
        cron_controller=cron_controller,
    )
    log_agentos(logger, logging.INFO, "revocation.assembled", endpoints=len(endpoints))
    return runtime


__all__ = [
    "SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
    "STARTUP_READY_TIMEOUT_SECONDS",
    "RevocationRuntime",
    "assemble_revocation",
]
