# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Close the connections of a deleted account, once the subscription says so.

The connection index only records what belongs to which account. This module
is the action that follows a ``user`` record: every connection the process
holds for the account is closed with 1008 ``account revoked``, each on its
own. A connection that cannot be closed neither stops the others nor undoes
the account's revocation, which was decided before and does not depend on
this.

The same action serves one other moment. When the subscription has been
paused for longer than the deployment tolerates, this process no longer
knows which accounts are deleted; every connection it holds is then closed
with 1013, so that nothing is served on a view that stale. The assembler
decides when that moment has come and calls :func:`close_all_connections`.

Closing waits on the network, so it does not run where the subscription calls
its callbacks: :class:`ConnectionCloser` hands it to :class:`BackgroundJobs`
and returns at once. One account's slow connections thus never hold up the
records behind that account's own.

:class:`ConnectionCloser` provides the ``on_revoke`` callback that whatever
assembles the subscription hands to :class:`RevocationSubscription`, and it
owns the jobs it schedules: nothing here starts or stops anything on its own.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import Any

from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.connections import ConnectionIndex
from agent_gateway.extensions.agentos.auth_revocation.event import DeletionMark
from agent_gateway.extensions.agentos.auth_revocation.jobs import BackgroundJobs

#: The close code and reason a deleted account's connections are closed with.
REVOKED_CLOSE_CODE = 1008
REVOKED_CLOSE_REASON = "account revoked"

#: What every connection is closed with while this process's view of account
#: validity is too stale to serve on. 1013 is "try again later": the client
#: keeps its credentials and reconnects, unlike after 1008.
UNAVAILABLE_CLOSE_CODE = 1013
UNAVAILABLE_CLOSE_REASON = "account status unavailable"

#: How long one close may take. A close that does not finish is abandoned so
#: that one stuck connection cannot hold up the account's other connections.
CLOSE_TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)


async def _close_within(connection: Any, *, code: int, reason: str) -> BaseException | None:
    """Close one connection; return what stopped it, or ``None`` when its ``close`` returned.

    A close that takes longer than :data:`CLOSE_TIMEOUT_SECONDS` comes back
    as a ``TimeoutError``. Whatever it is, the caller reports it and goes on
    with the next connection.
    """
    try:
        await asyncio.wait_for(connection.close(code=code, reason=reason), timeout=CLOSE_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - returned to the caller, which reports it
        return exc
    return None


async def close_account_connections(index: ConnectionIndex[Any], user_id: str) -> int:
    """Close every connection *index* holds for *user_id*; return how many answered.

    Connections are taken in registration order. Something registered without
    a ``close`` (an HTTP request, whose delivery the entries stop by
    themselves) is passed over; a close that raises or exceeds
    :data:`CLOSE_TIMEOUT_SECONDS` is logged and left alone, and the others
    are still closed.

    The count is the number of connections whose ``close`` returned normally.
    It is not the number of close frames that reached a client: the web
    entry's adapter, for one, also returns normally when its connection is
    already closed or when sending the frame failed.
    """
    closed = 0
    for connection in index.connections(user_id):
        if not callable(getattr(connection, "close", None)):
            continue
        failure = await _close_within(connection, code=REVOKED_CLOSE_CODE, reason=REVOKED_CLOSE_REASON)
        if isinstance(failure, TimeoutError):
            log_agentos(
                logger, logging.WARNING, "revocation.close_timed_out",
                user_id=user_id, timeout_seconds=CLOSE_TIMEOUT_SECONDS,
            )
        elif failure is not None:
            log_agentos(
                logger, logging.WARNING, "revocation.close_failed", user_id=user_id,
                error=f"{type(failure).__name__}: {failure}",
            )
        else:
            closed += 1
    log_agentos(logger, logging.INFO, "revocation.closed", user_id=user_id, close_returned=closed)
    return closed


async def close_all_connections(index: ConnectionIndex[Any]) -> int:
    """Close every connection *index* holds, whichever account it belongs to; return how many answered.

    This is what runs once the subscription has been paused for longer than
    the deployment tolerates. The connections are taken before any is closed,
    because closing one makes its entry unregister it. What cannot be closed
    is logged and left alone, as in :func:`close_account_connections`.
    """
    connections = index.all_connections()
    closed = 0
    for connection in connections:
        if not callable(getattr(connection, "close", None)):
            continue
        failure = await _close_within(connection, code=UNAVAILABLE_CLOSE_CODE, reason=UNAVAILABLE_CLOSE_REASON)
        if isinstance(failure, TimeoutError):
            log_agentos(logger, logging.WARNING, "revocation.unavailable_close_timed_out", timeout_seconds=CLOSE_TIMEOUT_SECONDS)
        elif failure is not None:
            log_agentos(logger, logging.WARNING, "revocation.unavailable_close_failed", error=f"{type(failure).__name__}: {failure}")
        else:
            closed += 1
    log_agentos(
        logger, logging.INFO, "revocation.unavailable_closed",
        connections=len(connections), close_returned=closed,
    )
    return closed


class ConnectionCloser:
    """Close the connections of deleted accounts in the background, one job per account.

    ``on_revoke`` is the subscription's callback. It returns as soon as the
    closing is scheduled. A record for an account whose closing is still
    running does not start a second one; the account's connections are closed
    once more when the running job has finished. ``drain`` waits for the
    closing scheduled so far; ``aclose`` gives up on what is still running.
    """

    def __init__(self, index: ConnectionIndex[Any]) -> None:
        self._jobs: BackgroundJobs[str] = BackgroundJobs(
            partial(close_account_connections, index), name="agentos-revocation-close",
        )

    async def on_revoke(self, mark: DeletionMark) -> None:
        """Schedule the closing of the deleted account's connections."""
        self._jobs.submit(mark.user_id)

    async def drain(self) -> None:
        """Wait until every closing scheduled so far has finished."""
        await self._jobs.drain()

    async def aclose(self) -> None:
        """Give up on the closing still running, and wait until it has ended."""
        await self._jobs.aclose()


__all__ = [
    "CLOSE_TIMEOUT_SECONDS",
    "REVOKED_CLOSE_CODE",
    "REVOKED_CLOSE_REASON",
    "UNAVAILABLE_CLOSE_CODE",
    "UNAVAILABLE_CLOSE_REASON",
    "ConnectionCloser",
    "close_account_connections",
    "close_all_connections",
]
