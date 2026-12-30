import asyncio
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.im_platforms.feishu.feishu_streaming_card import (
    CardKitError,
    FeishuStreamingSession,
)


@pytest.mark.asyncio
async def test_flushes_text_added_while_card_update_is_in_flight():
    """A delta received during an update must schedule a follow-up update."""
    written: list[str] = []
    first_update_started = asyncio.Event()
    session: FeishuStreamingSession

    class FakeCardKit:
        async def create_card(self) -> str:
            return "card-1"

        async def update_content(self, _card_id: str, content: str, _sequence: int) -> None:
            written.append(content)
            if content == "first":
                session.replace("second")
                first_update_started.set()

        async def close_card(self, _card_id: str, _summary: str, _sequence: int) -> None:
            return None

    async def send_card(_content: str) -> None:
        return None

    session = FeishuStreamingSession(FakeCardKit(), send_card, debounce_ms=0)
    await session.start()
    session.replace("first")

    await first_update_started.wait()
    for _ in range(5):
        await asyncio.sleep(0)

    assert written == ["first", "second"]


@pytest.mark.parametrize("phase", ["flush", "final", "close", "both"])
async def test_finalization_closes_once_and_preserves_the_first_error(phase):
    client = AsyncMock()
    client.create_card.return_value = "card"
    session = FeishuStreamingSession(client, AsyncMock(), debounce_ms=0)
    await session.start()
    write_error, close_error = CardKitError("write"), CardKitError("close")
    if phase != "close":
        client.update_content.side_effect = write_error
    if phase in {"close", "both"}:
        client.close_card.side_effect = close_error
    if phase == "flush":
        session.replace("partial")
        await asyncio.wait_for(asyncio.wait([session._flush_task]), 2)

    for _ in range(2):
        with pytest.raises(CardKitError) as caught:
            await session.finalize("complete")
        assert caught.value is (close_error if phase == "close" else write_error)
    assert not session.is_active
    client.update_content.assert_awaited_once_with("card", "partial" if phase == "flush" else "complete", 1)
    client.close_card.assert_awaited_once_with("card", "complete" if phase == "close" else "", 2)


async def test_concurrent_finalization_freezes_one_snapshot_and_joins_its_close():
    entered, release = asyncio.Event(), asyncio.Event()
    client = AsyncMock()
    client.create_card.return_value = "card"
    session = FeishuStreamingSession(client, AsyncMock())
    await session.start()

    async def write(*args):
        entered.set()
        await release.wait()

    client.update_content.side_effect = write
    first = asyncio.create_task(session.finalize("final"))
    await asyncio.wait_for(entered.wait(), 2)
    second = asyncio.create_task(session.finalize())
    try:
        await asyncio.sleep(0)
        assert not second.done()
        session.replace("late")
        client.close_card.assert_not_awaited()
    finally:
        release.set()
        results = await asyncio.gather(first, second)
    assert results == ["final", "final"]
    client.update_content.assert_awaited_once_with("card", "final", 1)
    client.close_card.assert_awaited_once_with("card", "final", 2)
    with pytest.raises(CardKitError):
        await session.finalize("different final")


async def test_empty_finalization_skips_update_and_closes_once():
    client = AsyncMock()
    client.create_card.return_value = "card"
    session = FeishuStreamingSession(client, AsyncMock())
    await session.start()
    assert await session.finalize() == ""
    assert await session.finalize() == ""
    client.update_content.assert_not_awaited()
    client.close_card.assert_awaited_once_with("card", "", 1)


async def test_later_snapshot_supersedes_failed_flush_without_logging_content(caplog):
    client = AsyncMock()
    client.create_card.return_value = "card"
    session = FeishuStreamingSession(client, AsyncMock(), debounce_ms=0)
    await session.start()
    client.update_content.side_effect = [CardKitError("private detail"), None]
    session.replace("first")
    await asyncio.wait_for(asyncio.wait([session._flush_task]), 2)
    session.replace("second")
    assert await session.finalize() == "second"
    client.update_content.assert_awaited_with("card", "second", 2)
    client.close_card.assert_awaited_once_with("card", "second", 3)
    assert "CardKitError" in caplog.text
    assert "private detail" not in caplog.text


async def test_cancelled_waiter_leaves_the_inflight_flush_and_final_write_in_order():
    entered, release = asyncio.Event(), asyncio.Event()
    events = []
    pending = set()
    client = AsyncMock()
    client.create_card.return_value = "card"

    async def write(_card, text, sequence):
        if text == "part":
            entered.set()
            await release.wait()
        events.append((sequence, text))

    client.update_content.side_effect = write
    client.close_card.side_effect = lambda _, text, seq: events.append((seq, f"close:{text}"))
    session = FeishuStreamingSession(client, AsyncMock(), debounce_ms=0, finalizers=pending)
    await session.start()
    session.replace("part")
    await asyncio.wait_for(entered.wait(), 2)
    sender = asyncio.create_task(session.finalize("partial answer"))
    try:
        await asyncio.sleep(0)
        sender.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(sender, 2)
        assert not events and len(pending) == 1
    finally:
        release.set()
        await asyncio.wait_for(session.finalize(), 2)
    assert events == [(1, "part"), (2, "partial answer"), (3, "close:partial answer")]
    assert not pending
