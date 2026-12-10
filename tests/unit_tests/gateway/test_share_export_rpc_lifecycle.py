# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A share export must release every registered RPC, even if it never completes."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from agent_gateway.channel_manager.web import share_snapshot as snapshot


@pytest.mark.parametrize("code,status", [("NOT_FOUND", 404), ("FORBIDDEN", 403), ("UNAUTHORIZED", 403), ("BUSY", 502)])
async def test_metadata_error_releases_outbound(monkeypatch, code, status):
    frame = {"type": "res", "ok": False, "code": code, "error": "metadata unavailable"}
    outbound = SimpleNamespace(wait_response=AsyncMock(return_value=frame))
    monkeypatch.setattr(snapshot, "_dispatch", AsyncMock(return_value=(outbound, "request", None)))
    channel = SimpleNamespace(unregister_request_outbound=AsyncMock())

    with pytest.raises(HTTPException) as failure:
        await snapshot.get_share_session_metadata(None, channel, "session")

    assert failure.value.status_code == status
    assert failure.value.detail == "metadata unavailable"
    channel.unregister_request_outbound.assert_awaited_once_with(outbound)


async def test_cancelled_history_read_unregisters_active_page(monkeypatch):
    reading = asyncio.Event()

    async def frames(rid, *, timeout):
        reading.set()
        await asyncio.Future()
        yield {}

    outbound = SimpleNamespace(iter_sse_frames=frames)
    monkeypatch.setattr(snapshot, "_dispatch", AsyncMock(return_value=(outbound, "request", None)))
    channel = SimpleNamespace(unregister_request_outbound=AsyncMock())
    task = asyncio.create_task(snapshot.build_share_snapshot(None, channel, "session", metadata={}))
    try:
        await asyncio.wait_for(reading.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    channel.unregister_request_outbound.assert_awaited_once_with(outbound)


@pytest.mark.parametrize("cursors", [[None], [""], ["older", "oldest", "older"]])
async def test_invalid_history_cursor_releases_pages_before_reporting_failure(monkeypatch, cursors):
    active = []
    released = []
    requested = []

    async def dispatch(request, channel, method, params, stream):
        assert not active, "previous page is still registered"
        requested.append(params["cursor"])
        next_cursor = cursors[len(requested) - 1]

        async def frames(rid, *, timeout):
            yield {"type": "event", "event": "history.message",
                   "payload": {"status": "done", "has_more": True, "next_cursor": next_cursor}}

        outbound = SimpleNamespace(iter_sse_frames=frames)
        active.append(outbound)
        return outbound, "request", None

    async def release(outbound):
        assert active.pop() is outbound
        released.append(outbound)

    monkeypatch.setattr(snapshot, "_dispatch", dispatch)
    channel = SimpleNamespace(unregister_request_outbound=release)
    with pytest.raises(HTTPException) as failure:
        await snapshot.build_share_snapshot(None, channel, "session", metadata={})

    assert (failure.value.status_code, failure.value.detail) == (502, "share_export_history_cursor_invalid")
    assert requested == [None, *cursors[:-1]]
    assert len(released) == len(requested)
    assert not active
