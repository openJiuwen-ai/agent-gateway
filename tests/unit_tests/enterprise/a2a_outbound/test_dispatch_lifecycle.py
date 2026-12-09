# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import asyncio
from unittest.mock import AsyncMock

import pytest
from a2a.types import (
    Artifact,
    Message,
    Part,
    Role,
    StreamResponse,
    Task,
    TaskState,
    TaskStatus,
)

from agent_gateway.enterprise.capabilities.a2a_manager.outbound.dispatcher import (
    A2AOutboundDispatcher,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.errors import (
    A2AOutboundError,
    A2AOutboundErrorCode,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.models import (
    A2AOutboundAvailability,
)


def remote_task(state, *, text=None):
    artifacts = [] if text is None else [
        Artifact(artifact_id="output", parts=[Part(text=text)])
    ]
    return Task(
        id="remote-1",
        context_id="context-1",
        status=TaskStatus(state=state),
        artifacts=artifacts,
    )


class RemoteClient:
    def __init__(self, *events):
        self.events = events
        self.submissions = []
        self.get_task = AsyncMock()
        self.cancel_task = AsyncMock()
        self.close = AsyncMock()

    async def send_message(self, request, *, context=None):
        self.submissions.append((request, context))
        for event in self.events:
            if isinstance(event, Exception):
                raise event
            yield event


def make_dispatcher(repository, *clients, **options):
    return A2AOutboundDispatcher(
        repository, client_builder=AsyncMock(side_effect=clients),
        query_interval_seconds=0, **options,
    )


async def submit(dispatcher, **overrides):
    values = {
        "agent_id": "agent-1",
        "task": "Summarize the sample",
        "mode": "async",
        "source_session_id": "session-1",
    }
    return await dispatcher.dispatch(**(values | overrides))


@pytest.fixture
async def registered(repository, agent_factory):
    return await repository.create_agent(agent_factory())


async def test_async_submission_returns_at_acceptance_and_persists_correlation(
    repository, registered,
):
    client = RemoteClient(
        StreamResponse(task=remote_task(TaskState.TASK_STATE_SUBMITTED)),
        AssertionError("async submit must return once the remote task is accepted"),
    )
    result = await submit(make_dispatcher(repository, client))
    assert result["ok"] is True
    assert result["status"] == "accepted"
    assert "next_action" in result
    assert "remote_task_id" not in result
    assert "remote_context_id" not in result
    record = await repository.get_dispatch(result["dispatch_id"])
    assert record.remote_task_id == "remote-1"
    assert record.remote_context_id == "context-1"
    assert record.accepted_at is not None
    request, context = client.submissions[0]
    assert request.message.message_id == record.request_message_id
    assert request.message.role == Role.ROLE_USER
    assert request.message.parts[0].text == "Summarize the sample"
    assert request.configuration.return_immediately is True
    assert context.timeout == registered.connect_timeout_seconds
    client.get_task.assert_not_awaited()
    client.close.assert_awaited_once()


async def test_sync_submission_polls_and_returns_artifact_text(repository, registered):
    client = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    client.get_task.return_value = remote_task(TaskState.TASK_STATE_COMPLETED, text="summary")
    result = await submit(make_dispatcher(repository, client), mode="sync")
    assert result["status"] == "completed"
    assert result["result"]["text"] == "summary"
    assert result["finished_at"] is not None
    assert client.submissions[0][1] is None
    assert client.get_task.await_args.args[0].id == "remote-1"
    client.close.assert_awaited_once()
    saved = await repository.get_dispatch(result["dispatch_id"])
    assert saved.last_polled_at is not None
    assert saved.result == result["result"]


@pytest.mark.parametrize("mode", ["sync", "async"])
async def test_immediate_reply_finishes_without_polling(repository, registered, mode):
    client = RemoteClient(StreamResponse(message=Message(
        message_id="reply",
        role=Role.ROLE_AGENT,
        parts=[Part(text="immediate answer")],
    )))
    result = await submit(make_dispatcher(repository, client), mode=mode)
    assert result["status"] == "completed"
    assert result["result"]["text"] == "immediate answer"
    client.get_task.assert_not_awaited()
    client.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("state", "status"),
    [
        (TaskState.TASK_STATE_COMPLETED, "completed"),
        (TaskState.TASK_STATE_FAILED, "failed"),
        (TaskState.TASK_STATE_CANCELED, "canceled"),
        (TaskState.TASK_STATE_REJECTED, "rejected"),
        (TaskState.TASK_STATE_INPUT_REQUIRED, "input_required"),
        (TaskState.TASK_STATE_AUTH_REQUIRED, "auth_required"),
    ],
)
async def test_query_projects_and_persists_remote_state(repository, registered, state, status):
    send = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    poll = RemoteClient()
    poll.get_task.return_value = remote_task(state)
    dispatcher = make_dispatcher(repository, send, poll)
    created = await submit(dispatcher)
    result = await dispatcher.query_dispatch(created["dispatch_id"], source_session_id="session-1")
    assert result["status"] == status
    assert result["accepted_at"] == created["accepted_at"]
    stored = await repository.get_dispatch(created["dispatch_id"])
    assert stored.status.value == status
    assert stored.last_polled_at is not None
    poll.close.assert_awaited_once()


async def test_query_failure_can_be_reconciled_by_later_query(repository, registered):
    send = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    broken = RemoteClient()
    broken.get_task.side_effect = ConnectionError("remote connection closed")
    recovered = RemoteClient()
    recovered.get_task.return_value = remote_task(TaskState.TASK_STATE_COMPLETED, text="done")
    dispatcher = make_dispatcher(repository, send, broken, recovered)
    created = await submit(dispatcher)
    dispatch_id = created["dispatch_id"]
    failed = await dispatcher.query_dispatch(dispatch_id, source_session_id="session-1")
    assert failed["status"] == "unknown"
    assert failed["error_code"] == A2AOutboundErrorCode.REMOTE_STATUS_UNKNOWN.value
    done = await dispatcher.query_dispatch(dispatch_id, source_session_id="session-1")
    assert done["status"] == "completed"
    assert done["error_code"] is None
    assert done["result"]["text"] == "done"
    broken.close.assert_awaited_once()
    recovered.close.assert_awaited_once()


@pytest.mark.parametrize("first", ["query", "cancel"])
async def test_concurrent_query_and_cancel_preserve_first_terminal_result(
    repository, registered, first,
):
    send = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    remote = RemoteClient()
    started, release, follower_started = asyncio.Event(), asyncio.Event(), asyncio.Event()
    expected = "completed" if first == "query" else "canceled"
    state = (
        TaskState.TASK_STATE_COMPLETED if first == "query" else TaskState.TASK_STATE_CANCELED
    )

    async def respond(*_args, **_kwargs):
        started.set()
        await release.wait()
        return remote_task(state)

    first_rpc, second_rpc = (
        (remote.get_task, remote.cancel_task) if first == "query"
        else (remote.cancel_task, remote.get_task)
    )
    first_rpc.side_effect = respond
    dispatcher = make_dispatcher(repository, send, remote)
    dispatch_id = (await submit(dispatcher))["dispatch_id"]
    follow = {"source_session_id": "session-1"}
    query, cancel = dispatcher.query_dispatch, dispatcher.cancel_dispatch
    leader, follower = (query, cancel) if first == "query" else (cancel, query)

    async def run_follower():
        follower_started.set()
        return await follower(dispatch_id, **follow)

    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        leading = group.create_task(leader(dispatch_id, **follow))
        await started.wait()
        following = group.create_task(run_follower())
        await follower_started.wait()
        release.set()
    assert leading.result()["status"] == following.result()["status"] == expected
    assert (await repository.get_dispatch(dispatch_id)).status.value == expected
    first_rpc.assert_awaited_once()
    second_rpc.assert_not_awaited()
    remote.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"task": "  "}, A2AOutboundErrorCode.TASK_INVALID),
        ({"task": "x" * 65537}, A2AOutboundErrorCode.TASK_INVALID),
        ({"mode": "later"}, A2AOutboundErrorCode.MODE_INVALID),
        ({"source_session_id": ""}, A2AOutboundErrorCode.DISPATCH_REJECTED),
        ({"agent_id": "missing"}, A2AOutboundErrorCode.AGENT_NOT_REGISTERED),
    ],
)
async def test_preflight_rejection_creates_no_dispatch(repository, registered, overrides, code):
    with pytest.raises(A2AOutboundError) as error:
        await submit(make_dispatcher(repository), **overrides)
    assert error.value.code is code
    assert await repository.list_dispatches() == []


@pytest.mark.parametrize(
    ("agent_overrides", "code"),
    [
        ({"enabled": False}, A2AOutboundErrorCode.AGENT_DISABLED),
        (
            {"availability": A2AOutboundAvailability.REVIEW_REQUIRED},
            A2AOutboundErrorCode.AGENT_REVIEW_REQUIRED,
        ),
        (
            {"availability": A2AOutboundAvailability.UNREACHABLE},
            A2AOutboundErrorCode.AGENT_UNAVAILABLE,
        ),
    ],
)
async def test_unavailable_registration_creates_no_dispatch(
    repository, agent_factory, agent_overrides, code,
):
    await repository.create_agent(agent_factory(**agent_overrides))
    with pytest.raises(A2AOutboundError) as error:
        await submit(make_dispatcher(repository))
    assert error.value.code is code
    assert await repository.list_dispatches() == []


@pytest.mark.parametrize("operation", ["query_dispatch", "cancel_dispatch"])
@pytest.mark.parametrize(
    "changed_owner",
    [
        {"source_session_id": "another-session"},
        {"source_user_id": "another-user"},
        {"source_resource_id": "another-resource"},
    ],
)
async def test_followup_checks_owner_before_contacting_remote(
    repository, registered, operation, changed_owner,
):
    send = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    dispatcher = make_dispatcher(repository, send)
    owner = {
        "source_session_id": "session-1",
        "source_user_id": "user-1",
        "source_resource_id": "resource-1",
    }
    created = await submit(dispatcher, **owner)
    with pytest.raises(A2AOutboundError) as error:
        await getattr(dispatcher, operation)(created["dispatch_id"], **(owner | changed_owner))
    assert error.value.code is A2AOutboundErrorCode.DISPATCH_NOT_FOUND
    assert (await repository.get_dispatch(created["dispatch_id"])).status.value == "working"


@pytest.mark.parametrize(
    ("remote_events", "code"),
    [
        ((), A2AOutboundErrorCode.REMOTE_STATUS_UNKNOWN),
        ((ConnectionError("unreachable"),), A2AOutboundErrorCode.DISPATCH_REJECTED),
    ],
)
async def test_submission_failure_closes_client_and_releases_capacity(
    repository, registered, remote_events, code,
):
    failing = RemoteClient(*remote_events)
    healthy = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    dispatcher = make_dispatcher(repository, failing, healthy, global_concurrency=1)
    failed = await submit(dispatcher)
    assert failed["status"] == "dispatch_failed"
    assert failed["error_code"] == code.value
    saved = await repository.get_dispatch(failed["dispatch_id"])
    assert saved.is_terminal
    assert saved.finished_at is not None
    assert (await submit(dispatcher))["status"] == "working"
    failing.close.assert_awaited_once()
    healthy.close.assert_awaited_once()


@pytest.mark.parametrize(
    ("global_limit", "agent_limit", "blocked_agent"),
    [(1, 2, "agent-2"), (2, 1, "agent-1")],
)
async def test_concurrency_limits_reject_excess_and_capacity_recovers(
    repository, registered, agent_factory, global_limit, agent_limit, blocked_agent,
):
    await repository.create_agent(agent_factory("agent-2"))
    entered, release = asyncio.Event(), asyncio.Event()
    event = StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING))

    class HeldClient(RemoteClient):
        async def send_message(self, request, *, context=None):
            entered.set()
            await release.wait()
            yield event

    held = HeldClient()
    later = RemoteClient(event)
    dispatcher = make_dispatcher(
        repository, held, later,
        global_concurrency=global_limit, agent_concurrency=agent_limit,
    )
    async with asyncio.timeout(10), asyncio.TaskGroup() as group:
        first = group.create_task(submit(dispatcher))
        await entered.wait()
        busy = await submit(dispatcher, agent_id=blocked_agent)
        release.set()
    assert first.result()["status"] == "working"
    assert busy["status"] == "dispatch_failed"
    assert busy["error_code"] == A2AOutboundErrorCode.OUTBOUND_BUSY.value
    assert (await repository.get_dispatch(busy["dispatch_id"])).is_terminal
    assert (await submit(dispatcher, agent_id=blocked_agent))["status"] == "working"
    held.close.assert_awaited_once()
    later.close.assert_awaited_once()


async def test_local_cancellation_cancels_accepted_remote_task(repository, registered):
    client = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    polling = asyncio.Event()

    async def wait_for_remote(*_args, **_kwargs):
        polling.set()
        await asyncio.Future()

    client.get_task.side_effect = wait_for_remote
    client.cancel_task.return_value = remote_task(TaskState.TASK_STATE_CANCELED)
    dispatcher = make_dispatcher(repository, client)
    async with asyncio.timeout(10):
        active = asyncio.create_task(submit(dispatcher, mode="sync"))
        try:
            await polling.wait()
        finally:
            active.cancel()
            with pytest.raises(asyncio.CancelledError):
                await active
    client.cancel_task.assert_awaited_once()
    assert client.cancel_task.await_args.args[0].id == "remote-1"
    client.close.assert_awaited_once()
    [stored] = await repository.list_dispatches()
    assert stored.status.value == "canceled"
    assert stored.finished_at is not None


async def test_sync_poll_timeout_preserves_remote_task_for_later_lookup(repository, registered):
    client = RemoteClient(StreamResponse(task=remote_task(TaskState.TASK_STATE_WORKING)))
    client.get_task.side_effect = TimeoutError("poll exceeded budget")
    recovered = RemoteClient()
    recovered.get_task.return_value = remote_task(TaskState.TASK_STATE_COMPLETED, text="done")
    dispatcher = make_dispatcher(repository, client, recovered)

    timed_out = await submit(dispatcher, mode="sync")
    assert timed_out["status"] == "timed_out"
    assert timed_out["error_code"] == A2AOutboundErrorCode.DISPATCH_TIMEOUT.value
    assert "next_action" in timed_out
    stored = await repository.get_dispatch(timed_out["dispatch_id"])
    assert stored.remote_task_id == "remote-1"
    assert stored.finished_at is None
    client.close.assert_awaited_once()

    done = await dispatcher.query_dispatch(timed_out["dispatch_id"], source_session_id="session-1")
    assert done["status"] == "completed"
    assert done["result"]["text"] == "done"
    assert done["error_code"] is None
