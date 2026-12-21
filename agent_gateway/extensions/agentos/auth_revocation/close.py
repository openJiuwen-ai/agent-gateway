# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Close the connections of a deleted account, once the subscription says so.

The connection index only records what belongs to which account. This module
is the action that follows a ``user`` record: every connection the process
holds for that account is closed with 1008 ``account revoked``, each on its
own. A connection that cannot be closed neither stops the others nor undoes
the account's revocation, which was decided before and does not depend on
this.

The callback is handed to :class:`RevocationSubscription` as ``on_revoke`` by
whatever assembles the subscription; nothing here starts or stops anything.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from agent_gateway.extensions.agentos.agentos_router.logutil import log_agentos
from agent_gateway.extensions.agentos.auth_revocation.connections import ConnectionIndex
from agent_gateway.extensions.agentos.auth_revocation.event import DeletionMark

#: The close code and reason a deleted account's connections are closed with.
REVOKED_CLOSE_CODE = 1008
REVOKED_CLOSE_REASON = "account revoked"

#: How long one close may take. A close that does not finish is abandoned so
#: that one stuck connection cannot hold up the account's other connections,
#: nor the subscription's processing of the records behind it.
CLOSE_TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)


async def close_account_connections(index: ConnectionIndex[Any], user_id: str) -> int:
    """Close every connection *index* holds for *user_id*; return how many closed.

    Connections are taken in registration order. Something registered without
    a ``close`` (an HTTP request, whose delivery the entries stop by
    themselves) is passed over; a close that raises or exceeds
    :data:`CLOSE_TIMEOUT_SECONDS` is logged and left alone, and the others
    are still closed.
    """
    closed = 0
    for connection in index.connections(user_id):
        close = getattr(connection, "close", None)
        if not callable(close):
            continue
        try:
            await asyncio.wait_for(
                close(code=REVOKED_CLOSE_CODE, reason=REVOKED_CLOSE_REASON),
                timeout=CLOSE_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            log_agentos(
                logger, logging.WARNING, "revocation.close_timed_out",
                user_id=user_id, timeout_seconds=CLOSE_TIMEOUT_SECONDS,
            )
        except Exception:
            log_agentos(logger, logging.WARNING, "revocation.close_failed", user_id=user_id)
        else:
            closed += 1
    log_agentos(logger, logging.INFO, "revocation.closed", user_id=user_id, closed=closed)
    return closed


def closes_revoked_connections(
    index: ConnectionIndex[Any],
) -> Callable[[DeletionMark], Awaitable[None]]:
    """Build the ``on_revoke`` callback that closes a deleted account's connections."""
    async def on_revoke(mark: DeletionMark) -> None:
        await close_account_connections(index, mark.user_id)

    return on_revoke


__all__ = [
    "CLOSE_TIMEOUT_SECONDS",
    "REVOKED_CLOSE_CODE",
    "REVOKED_CLOSE_REASON",
    "close_account_connections",
    "closes_revoked_connections",
]
