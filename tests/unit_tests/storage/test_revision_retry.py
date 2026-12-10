# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Retry boundaries shared by configuration repositories."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_gateway.storage.revision import RevisionConflictError, retry_on_revision_conflict


async def test_conflict_can_succeed_on_last_attempt():
    committed = {"revision": 19}
    write = AsyncMock(side_effect=[
        RevisionConflictError("row changed"),
        RevisionConflictError("row changed again"),
        committed,
    ])

    result = await retry_on_revision_conflict(write)

    assert result is committed
    assert write.await_count == 3


async def test_exhaustion_preserves_last_storage_error():
    latest = RevisionConflictError("expected revision 18")
    write = AsyncMock(side_effect=[RevisionConflictError("expected revision 17"), latest])

    with pytest.raises(RevisionConflictError) as raised:
        await retry_on_revision_conflict(write, attempts=2)

    assert raised.value is latest
    assert write.await_count == 2


@pytest.mark.parametrize("terminal", [OSError("write failed"), asyncio.CancelledError()])
async def test_non_conflict_after_retry_stops_writes(terminal):
    write = AsyncMock(side_effect=[RevisionConflictError("stale"), terminal])

    with pytest.raises(type(terminal)) as raised:
        await retry_on_revision_conflict(write)

    assert raised.value is terminal
    assert write.await_count == 2


@pytest.mark.parametrize("attempts", [0, -1])
async def test_invalid_attempt_budget_never_starts_a_write(attempts):
    write = AsyncMock()

    with pytest.raises(ValueError):
        await retry_on_revision_conflict(write, attempts=attempts)

    write.assert_not_called()
