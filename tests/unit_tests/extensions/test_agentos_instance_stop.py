"""Handler and dispatcher tests for AgentOS deletion marks."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json

from agent_gateway.extensions.agentos.auth_revocation.event import parse_deletion_mark
from agent_gateway.extensions.agentos.auth_revocation.instance_stop import (
    InstanceStopDispatcher,
    InstanceStopHandler,
)

_USER_ID = "11111111-2222-3333-4444-555555555555"
_INSTANCE_ID = "adx-1"
_KEY = f"/agentos/manager/delete/{_USER_ID}/{_INSTANCE_ID}".encode()
_VALUE = json.dumps(
    {
        "user_id": _USER_ID,
        "user_name": "dwq",
        "scope": "sandbox",
        "agent_type": "DeepSeek Harness",
    }
).encode()
_USER_VALUE = json.dumps(
    {
        "user_id": _USER_ID,
        "user_name": "dwq",
        "scope": "user",
        "agent_type": "",
    }
).encode()


def _mark(instance_id: str = _INSTANCE_ID):
    key = f"/agentos/manager/delete/{_USER_ID}/{instance_id}".encode()
    return parse_deletion_mark(key, _VALUE, revision=5)


def _user_mark():
    return parse_deletion_mark(
        f"/agentos/manager/delete/{_USER_ID}".encode(), _USER_VALUE, revision=5
    )


async def _until(condition, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.005)


async def test_handler_delegates_the_matching_instance_to_managed_stop() -> None:
    calls: list[tuple[str, str, str]] = []

    async def stop_instance(user_name: str, agent_type: str, instance_id: str) -> bool:
        calls.append((user_name, agent_type, instance_id))
        return True

    handler = InstanceStopHandler(stop_instance)
    assert await handler(_mark()) is True
    assert calls == [("dwq", "DeepSeek Harness", _INSTANCE_ID)]


async def test_handler_propagates_not_matched_from_managed_stop() -> None:
    calls: list[tuple[str, str, str]] = []

    async def stop_instance(user_name: str, agent_type: str, instance_id: str) -> bool:
        calls.append((user_name, agent_type, instance_id))
        return False

    handler = InstanceStopHandler(stop_instance)
    assert await handler(_mark()) is False
    assert calls == [("dwq", "DeepSeek Harness", _INSTANCE_ID)]


async def test_handler_stops_all_user_instances_when_capability_is_injected() -> None:
    calls: list[str] = []

    async def stop_instance(*_args) -> bool:
        raise AssertionError("sandbox capability must not be used for a user mark")

    async def stop_user_instances(user_name: str) -> bool:
        calls.append(user_name)
        return True

    handler = InstanceStopHandler(
        stop_instance, stop_user_instances=stop_user_instances
    )
    assert await handler(_user_mark()) is True
    assert calls == ["dwq"]


async def test_handler_fails_closed_without_user_stop_capability() -> None:
    calls: list[tuple[str, str, str]] = []

    async def stop_instance(user_name: str, agent_type: str, instance_id: str) -> bool:
        calls.append((user_name, agent_type, instance_id))
        return True

    handler = InstanceStopHandler(stop_instance)
    assert await handler(_user_mark()) is False
    assert calls == []


async def test_handler_skips_incomplete_marks() -> None:
    calls: list[tuple[str, str, str]] = []

    async def stop_instance(user_name: str, agent_type: str, instance_id: str) -> bool:
        calls.append((user_name, agent_type, instance_id))
        return True

    handler = InstanceStopHandler(stop_instance)
    base = _mark()
    for broken in (
        replace(base, username=""),
        replace(base, agent_type=""),
        replace(base, inst_id=""),
    ):
        assert await handler(broken) is False
    assert calls == []


async def test_handler_has_no_private_manager_dependency() -> None:
    """The old adapter reached into _agent_manager; the new seam is a callable."""
    async def stop_instance(user_name: str, agent_type: str, instance_id: str) -> bool:
        return True

    handler = InstanceStopHandler(stop_instance)
    assert not hasattr(handler, "_client")
    assert await handler(_mark()) is True


async def test_handler_accepts_an_object_exposing_bound_capabilities() -> None:
    calls: list[tuple] = []

    class Router:
        async def stop_instance(self, user_name: str, agent_type: str, instance_id: str) -> bool:
            calls.append(("instance", user_name, agent_type, instance_id))
            return True

        async def stop_user_instances(self, user_name: str) -> bool:
            calls.append(("user", user_name))
            return True

    handler = InstanceStopHandler(Router())
    assert await handler(_mark()) is True
    assert await handler(_user_mark()) is True
    assert calls == [
        ("instance", "dwq", "DeepSeek Harness", _INSTANCE_ID),
        ("user", "dwq"),
    ]


async def test_dispatcher_runs_slow_stop_in_background_and_deduplicates():
    started = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()
    calls: list[tuple[bytes, int]] = []

    async def on_stop(mark) -> bool:
        calls.append((mark.key, mark.revision))
        started.set()
        await release.wait()
        finished.set()
        return True

    dispatcher = InstanceStopDispatcher(on_stop, retry_delay=0)
    mark = _mark()

    await asyncio.wait_for(dispatcher(mark), timeout=1.0)
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await asyncio.wait_for(dispatcher(mark), timeout=1.0)
    assert calls == [(mark.key, mark.revision)]

    release.set()
    await asyncio.wait_for(finished.wait(), timeout=1.0)
    await _until(lambda: not dispatcher._tasks)


async def test_dispatcher_retries_failed_stop_with_bounded_attempts():
    attempts = 0

    async def on_stop(mark) -> bool:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("transient")
        return True

    dispatcher = InstanceStopDispatcher(on_stop, max_attempts=3, retry_delay=0)
    await dispatcher(_mark())
    await _until(lambda: attempts == 3 and not dispatcher._tasks)
    assert attempts == 3

    failed_attempts = 0

    async def always_fail(mark) -> bool:
        nonlocal failed_attempts
        failed_attempts += 1
        raise RuntimeError("still failing")

    failing = InstanceStopDispatcher(always_fail, max_attempts=2, retry_delay=0)
    await failing(_mark())
    await _until(lambda: failed_attempts == 2 and not failing._tasks)
    assert failed_attempts == 2


async def test_dispatcher_does_not_retry_unmatched_instance():
    calls = []

    async def on_stop(mark) -> bool:
        calls.append(mark)
        return False

    dispatcher = InstanceStopDispatcher(on_stop, max_attempts=3, retry_delay=0)
    await dispatcher(_mark())
    await _until(lambda: len(calls) == 1 and not dispatcher._tasks)
    await asyncio.sleep(0.02)
    assert len(calls) == 1


async def test_dispatcher_stop_cancels_background_tasks():
    started = asyncio.Event()
    release = asyncio.Event()

    async def on_stop(mark) -> bool:
        started.set()
        await release.wait()
        return True

    dispatcher = InstanceStopDispatcher(on_stop)
    await dispatcher(_mark())
    await asyncio.wait_for(started.wait(), timeout=1.0)
    await asyncio.wait_for(dispatcher.stop(), timeout=1.0)
    assert dispatcher._tasks == {}
