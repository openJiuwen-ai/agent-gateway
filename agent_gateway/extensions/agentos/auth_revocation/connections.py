# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The connections of one process, indexed by the IAM user UUID they belong to.

Every connection that passes a handshake lands here, so the revocation
subscription always finds what belongs to a deleted account. The index holds
no policy of its own: it takes a reference on the subscription for every
registered connection (the mark of a deleted account cannot be pruned while
one of its connections still runs), refuses to register an account that is
already revoked, and leaves closing connections to its callers.

Nothing in this module talks to the network. The connection type is a type
parameter, so the web, TUI and proxy entries can each register what they
have; the close action that a revocation triggers is a later batch.
"""

from __future__ import annotations

from typing import Generic, TypeVar

from agent_gateway.extensions.agentos.auth_revocation.service import RevocationSubscription

#: What an entry registers. Anything the entry can later close.
C = TypeVar("C")


class ConnectionIndex(Generic[C]):
    """Register this process's connections under the UUID of their account.

    All methods are synchronous and must run on the event loop the
    subscription runs on, like the subscription's own methods. Registered
    connections are kept in registration order.

    The index and the subscription share the UUID's case-insensitive form:
    ``register`` normalizes what it is given, exactly as ``is_revoked`` does.

    The index doubles as the gate the entries consult. Besides the marks of
    deleted accounts it carries one fact of its own, ``is_available``: the
    assembler clears it when the subscription has been paused for longer
    than the deployment tolerates, because a view of account validity that
    stale cannot be served on. The entries answer 503 (or close with 1013)
    while it is cleared; the index itself neither closes nor refuses.
    """

    def __init__(self, subscription: RevocationSubscription) -> None:
        self._subscription = subscription
        self._by_user: dict[str, list[C]] = {}
        self._available = True

    @property
    def is_available(self) -> bool:
        """Whether this process's view of account validity is current enough to serve on."""
        return self._available

    def set_available(self, available: bool) -> None:
        """Record whether the view is current enough to serve on; the assembler calls this."""
        self._available = bool(available)

    def register(self, user_id: str, connection: C) -> bool:
        """Admit *connection* for *user_id*; ``False`` refuses a revoked account.

        The reference is taken before the revocation check, so a mark that
        arrives in between cannot be pruned out from under this handshake.
        A refused registration takes no reference and leaves no trace: the
        caller is expected to reject or close the connection itself.
        Registering the same connection twice for the same account is
        idempotent and takes no second reference, so one ``unregister``
        always ends it; for a different account it is the caller's mistake.
        """
        key = _key(user_id)
        connections = self._by_user.get(key, [])
        if any(connection is entry for entry in connections):
            return True  # Already registered; a second reference would leak.
        self._subscription.retain_user(user_id)
        if self._subscription.is_revoked(user_id):
            self._subscription.release_user(user_id)
            return False
        self._by_user.setdefault(key, []).append(connection)
        return True

    def unregister(self, user_id: str, connection: C) -> None:
        """Remove *connection* and give up the reference its registration took.

        Unregistering a connection that was never registered does nothing,
        so teardown paths that run twice stay safe.
        """
        key = _key(user_id)
        connections = self._by_user.get(key)
        if connections is None:
            return
        remaining = [entry for entry in connections if entry is not connection]
        if len(remaining) == len(connections):
            return  # Not registered under this account; nothing to release.
        if remaining:
            self._by_user[key] = remaining
        else:
            del self._by_user[key]
        self._subscription.release_user(user_id)

    def connections(self, user_id: str) -> tuple[C, ...]:
        """The connections registered for *user_id*, in registration order."""
        return tuple(self._by_user.get(_key(user_id), ()))

    def all_connections(self) -> tuple[C, ...]:
        """Every registered connection: by account in the order of ``user_ids``, in registration order within an account."""
        return tuple(
            connection for user_id in self.user_ids() for connection in self._by_user[user_id]
        )

    def is_revoked(self, user_id: str) -> bool:
        """Whether *user_id*'s account is revoked, per the subscription.

        Entrypoints that hold a registered connection re-check through the
        index (the same object they registered with) before serving a request,
        so the gate they consult cannot drift from the gate that admitted them.
        """
        return self._subscription.is_revoked(user_id)

    def user_ids(self) -> tuple[str, ...]:
        """Every account with at least one registered connection, sorted."""
        return tuple(sorted(self._by_user))


def _key(user_id: str) -> str:
    """The index's account key: the UUID in the subscription's canonical form."""
    return str(user_id).strip().lower()
