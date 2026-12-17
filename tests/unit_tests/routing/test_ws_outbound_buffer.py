# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""WsOutboundBuffer: synchronous admission against count and byte budgets."""

from __future__ import annotations

import asyncio

import pytest

from agent_gateway.routing.ws_outbound_buffer import (
    AdmitResult,
    OutboundBudget,
    OutboundEncodeError,
    WsOutboundBuffer,
)


def _budget(**overrides: int) -> OutboundBudget:
    limits = {
        "normal_events": 4, "normal_bytes": 1_000,
        "reserve_events": 2, "reserve_bytes": 1_000,
    }
    return OutboundBudget(**{**limits, **overrides})


def _frame(text: str = "x", event: str = "chat.reasoning") -> dict:
    return {"type": "event", "event": event, "payload": {"content": text}}


def _size(text: str = "x") -> int:
    return WsOutboundBuffer.encode(_frame(text))[1]


def test_ordinary_frames_stop_at_the_normal_event_budget() -> None:
    buffer = WsOutboundBuffer(_budget())

    assert [buffer.admit(_frame(str(index))) for index in range(4)] == [AdmitResult.ADMITTED] * 4
    assert buffer.admit(_frame()) is AdmitResult.OVERLOADED
    assert buffer.admit(_frame()) is AdmitResult.OVERLOADED

    assert buffer.stop_reason == "normal_budget_exhausted"
    assert buffer.rejected_events == 2
    assert buffer.pending_events == 4
    assert buffer.peak_events == 4


def test_ordinary_frames_stop_at_the_normal_byte_budget() -> None:
    buffer = WsOutboundBuffer(_budget(normal_events=10, normal_bytes=_size() * 2))

    assert buffer.admit(_frame()) is AdmitResult.ADMITTED
    assert buffer.admit(_frame()) is AdmitResult.ADMITTED
    assert buffer.admit(_frame()) is AdmitResult.OVERLOADED
    assert buffer.pending_bytes == _size() * 2


def test_frame_larger_than_its_budget_names_the_reason() -> None:
    buffer = WsOutboundBuffer(_budget())

    assert buffer.admit(_frame("x" * 2_000)) is AdmitResult.OVERLOADED
    assert buffer.stop_reason == "event_exceeds_budget"


def test_critical_frames_fall_back_to_the_reserve() -> None:
    buffer = WsOutboundBuffer(_budget())

    for index in range(4):
        assert buffer.admit(_frame(str(index))) is AdmitResult.ADMITTED
    assert buffer.admit(_frame("final", "chat.final"), critical=True) is AdmitResult.ADMITTED
    assert buffer.admit(_frame("status", "chat.processing_status"), critical=True) is AdmitResult.ADMITTED
    assert buffer.admit(_frame("res", "chat.error"), critical=True) is AdmitResult.OVERLOADED

    assert buffer.stop_reason == "critical_budget_exhausted"
    assert buffer.pending_events == 6


def test_critical_frame_prefers_the_ordinary_budget() -> None:
    buffer = WsOutboundBuffer(_budget(normal_events=1))

    assert buffer.admit(_frame("final", "chat.final"), critical=True) is AdmitResult.ADMITTED

    # The critical frame took the single ordinary slot, so the reserve is still untouched.
    assert buffer.admit(_frame()) is AdmitResult.OVERLOADED
    assert buffer.stop_reason == "normal_budget_exhausted"


def test_critical_frame_evicts_queued_notices_before_overloading() -> None:
    buffer = WsOutboundBuffer(_budget(normal_events=3, reserve_events=0, reserve_bytes=0))
    for status in ("started", "completed"):
        assert buffer.admit(_frame(status, "chat.moa_status"), replaceable=True) is AdmitResult.ADMITTED
    assert buffer.admit(_frame("delta", "chat.delta")) is AdmitResult.ADMITTED

    assert buffer.admit(_frame("final", "chat.final"), critical=True) is AdmitResult.NOTICES_EVICTION

    assert buffer.stop_reason == ""
    assert buffer.dropped_notices == 2
    assert buffer.pending_events == 2
    assert buffer.qsize() == 2


def test_evicted_notices_are_handed_to_the_caller() -> None:
    evicted: list[dict] = []
    buffer = WsOutboundBuffer(
        _budget(normal_events=3, reserve_events=0, reserve_bytes=0), on_evicted=evicted.append,
    )
    for status in ("started", "completed"):
        buffer.admit(_frame(status, "chat.moa_status"), replaceable=True)
    buffer.admit(_frame("delta", "chat.delta"))

    assert buffer.admit(_frame("final", "chat.final"), critical=True) is AdmitResult.NOTICES_EVICTION

    # Only the notices are reported, in queue order, once each.
    assert evicted == [_frame("started", "chat.moa_status"), _frame("completed", "chat.moa_status")]
    assert [buffer.get_nowait(), buffer.get_nowait()] == [_frame("delta", "chat.delta"), _frame("final", "chat.final")]


def test_optional_notice_is_dropped_without_stopping_the_connection() -> None:
    buffer = WsOutboundBuffer(_budget())
    for index in range(4):
        buffer.admit(_frame(str(index)))

    assert buffer.admit(_frame("started", "chat.moa_status"), replaceable=True) is AdmitResult.NOTICE_DROPPED

    assert buffer.stop_reason == ""
    assert buffer.dropped_notices == 1
    assert buffer.rejected_events == 0


@pytest.mark.asyncio
async def test_frame_counts_against_the_budget_until_its_write_round_finishes() -> None:
    buffer = WsOutboundBuffer(_budget(normal_events=2))

    buffer.admit(_frame("first"))
    assert await buffer.get() == _frame("first")
    assert buffer.pending_events == 1

    buffer.admit(_frame("second"))
    assert buffer.admit(_frame("third")) is AdmitResult.OVERLOADED

    buffer.finish_round()
    assert buffer.pending_events == 1
    assert buffer.taken_events == 1


@pytest.mark.asyncio
async def test_get_waits_for_a_frame_and_ends_after_the_exit_request() -> None:
    buffer = WsOutboundBuffer(_budget())

    waiting = asyncio.create_task(buffer.get())
    await asyncio.sleep(0)
    assert not waiting.done()
    buffer.admit(_frame("only"))
    assert await asyncio.wait_for(waiting, timeout=1) == _frame("only")

    buffer.put_nowait(None)
    assert await asyncio.wait_for(buffer.get(), timeout=1) is None
    with pytest.raises(asyncio.QueueEmpty):
        buffer.get_nowait()


@pytest.mark.asyncio
async def test_exit_request_is_accepted_by_a_stopped_buffer() -> None:
    buffer = WsOutboundBuffer(_budget())
    for index in range(5):
        buffer.admit(_frame(str(index)))
    assert buffer.stop_reason

    buffer.put_nowait(None)

    assert [buffer.get_nowait() for _ in range(4)] == [_frame(str(index)) for index in range(4)]
    assert await buffer.get() is None


def test_exit_request_ends_admission_even_without_an_overload() -> None:
    buffer = WsOutboundBuffer(_budget())
    buffer.admit(_frame("queued before the exit request"))

    buffer.put_nowait(None)

    # A frame that arrives while the connection is being unregistered is refused, not queued.
    assert buffer.admit(_frame("late")) is AdmitResult.CLOSED
    assert buffer.stop_reason == ""
    assert buffer.rejected_events == 1
    assert buffer.pending_events == 1
    assert [buffer.get_nowait() for _ in range(1)] == [_frame("queued before the exit request")]


@pytest.mark.asyncio
async def test_unsent_frames_of_a_round_are_counted_apart_from_the_taken_ones() -> None:
    buffer = WsOutboundBuffer(_budget(normal_events=3))
    for text in ("sent", "dropped", "never attempted"):
        buffer.admit(_frame(text))
    round_frames = [await buffer.get(), await buffer.get(), await buffer.get()]

    # The writer sent the first frame and stopped before the other two.
    buffer.finish_round(unsent=2)

    assert buffer.taken_events == 1
    assert buffer.unsent_events == 2
    assert buffer.pending_events == 0
    assert round_frames == [_frame(text) for text in ("sent", "dropped", "never attempted")]


def test_unserializable_frame_is_reported_without_stopping_other_frames() -> None:
    buffer = WsOutboundBuffer(_budget())

    with pytest.raises(OutboundEncodeError):
        buffer.admit({"type": "event", "event": "chat.x", "payload": {"value": object()}})
    assert buffer.stop_reason == ""
    assert buffer.admit(_frame()) is AdmitResult.ADMITTED


def test_wire_text_encoded_at_admission_is_reused_for_unchanged_frames() -> None:
    buffer = WsOutboundBuffer(_budget())
    frame = _frame("hello")

    buffer.admit(frame)
    data = buffer.get_nowait()
    assert buffer.wire_of(data) == WsOutboundBuffer.encode(frame)[0]
    buffer.finish_round()
    assert buffer.wire_of(data) is None
