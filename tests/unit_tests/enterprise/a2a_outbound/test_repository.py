# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from agent_gateway.enterprise.capabilities.a2a_manager.outbound.locks import KeyedLockPool
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.models import (
    A2AOutboundDispatch,
    A2AOutboundDispatchMode,
    A2AOutboundDispatchStatus,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.repository import (
    A2A_OUTBOUND_DISPATCH_STORE_NAME,
    A2AOutboundRepository,
)


def dispatch(dispatch_id, *, user="alice", day=1, status="working"):
    timestamp = f"2026-01-{day:02d}T00:00:00Z"
    return A2AOutboundDispatch(
        dispatch_id=dispatch_id,
        agent_id="agent-1",
        agent_revision=1,
        mode=A2AOutboundDispatchMode.ASYNC,
        status=A2AOutboundDispatchStatus(status),
        request_message_id=f"message-{dispatch_id}",
        source_session_id=f"session-{user}",
        source_user_id=user,
        created_at=timestamp,
        updated_at=timestamp,
    )


async def test_dispatch_history_filters_before_pagination(repository):
    for item in (
        dispatch("first"),
        dispatch("bob", user="bob", day=4),
        dispatch("middle", day=2),
        dispatch("last", day=3),
    ):
        await repository.create_dispatch(item)
    page = await repository.list_dispatches(source_user_id="alice", limit=1, offset=1)
    assert [item.dispatch_id for item in page] == ["middle"]
    assert await repository.count_dispatches(source_user_id="alice") == 3
    assert await repository.count_dispatches(source_user_id="bob") == 1
    assert await repository.count_dispatches(source_user_id="missing") == 0


async def test_first_acceptance_and_terminal_result_survive_later_events(repository, store):
    await repository.create_dispatch(dispatch("work", status="created"))
    first = "2026-01-02T00:00:00Z"
    later = "2026-01-03T00:00:00Z"
    await repository.transition_dispatch("work", "accepted", accepted_at=first, updated_at=first)
    completed = await repository.transition_dispatch(
        "work", "completed", accepted_at=later, updated_at=later, result={"text": "done"},
    )
    reopened = A2AOutboundRepository(store)
    late_event = await reopened.transition_dispatch("work", "working", result={"text": "stale"})
    assert late_event == completed
    assert (await reopened.get_dispatch("work")).result == {"text": "done"}
    assert completed.accepted_at == first
    assert completed.finished_at == later


async def test_losing_compare_and_set_returns_winner(repository, store, monkeypatch):
    await repository.create_dispatch(dispatch("work"))
    update = store.update
    competing_result = {"text": "winner"}

    async def update_after_competitor(name, key, changes):
        assert name == A2A_OUTBOUND_DISPATCH_STORE_NAME
        await update(name, {"dispatch_id": "work"}, {
            "status": "completed",
            "result": competing_result,
            "finished_at": "2026-01-02T00:00:00Z",
        })
        return await update(name, key, changes)

    monkeypatch.setattr(store, "update", update_after_competitor)
    response = await repository.transition_dispatch("work", "canceled")
    assert response.status is A2AOutboundDispatchStatus.COMPLETED
    assert response.result == competing_result
    assert await repository.get_dispatch("work") == response


async def test_rejected_agent_rename_preserves_original_record(repository, agent_factory):
    original = await repository.create_agent(agent_factory())
    with pytest.raises(ValueError, match="cannot change agent_id"):
        await repository.update_agent(
            original.agent_id, lambda agent: replace(agent, agent_id="changed"),
        )
    assert await repository.get_agent(original.agent_id) == original
    assert await repository.get_agent("changed") is None


async def test_retention_combines_age_and_count_without_deleting_live_work(repository):
    for item in (
        dispatch("expired", status="completed"),
        dispatch("at-cutoff", day=3, status="canceled"),
        dispatch("newest", day=5, status="failed"),
        dispatch("still-working"),
        dispatch("unknown", status="unknown"),
        dispatch("timed-out", status="timed_out"),
    ):
        await repository.create_dispatch(item)
    now = datetime(2026, 1, 5, tzinfo=timezone.utc)
    assert await repository.cleanup_dispatches(now=now, max_age_days=2, max_records=0) == 1
    assert await repository.get_dispatch("at-cutoff") is not None
    assert await repository.cleanup_dispatches(now=now, max_age_days=0, max_records=1) == 1
    remaining = {item.dispatch_id for item in await repository.list_dispatches()}
    assert remaining == {"newest", "still-working", "unknown", "timed-out"}
    assert await repository.cleanup_dispatches(now=now, max_age_days=2, max_records=1) == 0


async def test_lock_pool_serializes_same_key_and_allows_other_keys():
    pool = KeyedLockPool()
    queued, entered = asyncio.Event(), asyncio.Event()

    async def contender():
        queued.set()
        async with pool.hold(" same-key "):
            entered.set()

    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        async with pool.hold("same-key"):
            group.create_task(contender())
            await queued.wait()
            async with pool.hold("other-key"):
                assert not entered.is_set()
        await entered.wait()
    assert pool.size == 0


async def test_cancelled_waiter_and_raising_holder_leave_lock_reusable():
    pool = KeyedLockPool()
    queued = asyncio.Event()

    async def contender():
        queued.set()
        async with pool.hold("key"):
            pytest.fail("cancelled contender acquired the held lock")

    async with asyncio.timeout(10):
        with pytest.raises(LookupError, match="holder failure"):
            async with pool.hold("key"):
                waiting = asyncio.create_task(contender())
                try:
                    await queued.wait()
                finally:
                    waiting.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await waiting
                raise LookupError("holder failure")
        assert pool.size == 0
        async with pool.hold("key"):
            assert pool.size == 1
    assert pool.size == 0
