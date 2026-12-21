# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Closing the connections of a deleted account.

The tests register stand-in connections on a real index and run the close
action on it: what gets closed and with which code, what is passed over,
and that one connection's failure or refusal to finish leaves the others
and the account's revocation untouched.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from agent_gateway.extensions.agentos.auth_revocation.close import (
    CLOSE_TIMEOUT_SECONDS,
    REVOKED_CLOSE_CODE,
    REVOKED_CLOSE_REASON,
    close_account_connections,
    closes_revoked_connections,
)
from agent_gateway.extensions.agentos.auth_revocation.connections import ConnectionIndex

ALICE = "0b9b8f6e-4c1d-4e7a-8f2b-1c3d5e7f9a0b"
BOB = "7a6c5d4e-3f2b-4c1d-8e0f-9a8b7c6d5e4f"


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
    """Records how it was closed; can be told to fail or to hang."""

    def __init__(self, *, fail: bool = False, hang: bool = False) -> None:
        self.fail = fail
        self.hang = hang
        self.closes: list[tuple[int, str]] = []

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closes.append((code, reason))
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


async def test_a_failing_close_does_not_stop_the_others() -> None:
    broken, healthy = Connection(fail=True), Connection()
    index, _ = _index(broken, healthy)

    assert await close_account_connections(index, ALICE) == 1  # Only the healthy one counts.
    assert healthy.closes != []


async def test_a_close_that_does_not_finish_is_abandoned() -> None:
    stuck, healthy = Connection(hang=True), Connection()
    index, _ = _index(stuck, healthy)

    closed = await asyncio.wait_for(close_account_connections(index, ALICE), timeout=30)

    assert closed == 1
    assert healthy.closes != []
    assert stuck.closes != []  # It was asked to close; it just never answered.


async def test_closing_twice_is_harmless() -> None:
    # The account is revoked once, but a caller may run the action again.
    alice = Connection()
    index, _ = _index(alice)

    await close_account_connections(index, ALICE)
    await close_account_connections(index, ALICE)

    assert len(alice.closes) == 2


async def test_the_callback_closes_the_connections_of_the_marked_account() -> None:
    alice = Connection()
    index, _ = _index(alice)
    bob = Connection()
    index.register(BOB, bob)
    on_revoke = closes_revoked_connections(index)

    await on_revoke(SimpleNamespace(user_id=ALICE))

    assert alice.closes != []
    assert bob.closes == []


def test_the_close_timeout_is_short_enough_for_the_subscription() -> None:
    # The subscription pauses a round whose oldest unapplied record has waited
    # 15 seconds. One stuck connection must not reach that on its own.
    assert CLOSE_TIMEOUT_SECONDS < 15.0
