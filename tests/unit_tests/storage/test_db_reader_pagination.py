# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A full-table read must not silently omit records or publish a partial page set."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.storage.backends.db import reader

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("count", [0, 2, 4, 5])
async def test_full_read_preserves_rows_filters_and_order_across_pages(monkeypatch, count):
    rows = [{"id": i, "settings": '{"enabled":true}'} for i in reversed(range(count))]

    async def page(table, *, filters, order_by, limit, offset):
        assert table == "settings"
        assert filters == {"active": True}
        assert order_by == "id DESC"
        return rows[offset:offset + limit]

    handler = SimpleNamespace(list_records=AsyncMock(side_effect=page))
    monkeypatch.setattr(reader, "_handler", AsyncMock(return_value=handler))
    monkeypatch.setattr(reader, "_PAGE_SIZE", 2)
    result = await reader.list_records("settings", {"active": True}, "id DESC")

    assert result == [
        {"id": i, "settings": {"enabled": True}} for i in reversed(range(count))
    ]
    assert handler.list_records.await_count == count // 2 + 1


async def test_later_page_failure_propagates_and_next_read_restarts(monkeypatch):
    handler = SimpleNamespace(list_records=AsyncMock(side_effect=[
        [{"id": 1}], ConnectionError("lost connection"), [{"id": 1}], [{"id": 2}], [],
    ]))
    monkeypatch.setattr(reader, "_handler", AsyncMock(return_value=handler))
    monkeypatch.setattr(reader, "_PAGE_SIZE", 1)

    with pytest.raises(ConnectionError, match="lost connection"):
        await reader.list_records("settings")
    assert await reader.list_records("settings") == [{"id": 1}, {"id": 2}]
    offsets = [call.kwargs["offset"] for call in handler.list_records.await_args_list]
    assert offsets == [0, 1, 0, 1, 2]
