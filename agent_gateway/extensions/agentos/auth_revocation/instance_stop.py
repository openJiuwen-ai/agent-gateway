"""Stop managed AgentOS instances when the management plane publishes deletion records."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from agent_gateway.extensions.agentos.auth_revocation.event import DeletionMark

logger = logging.getLogger(__name__)

StopInstance = Callable[[str, str, str], Awaitable[bool]]
StopUserInstances = Callable[[str], Awaitable[bool]]
StopHandler = Callable[[DeletionMark], Awaitable[Any]]


class InstanceStopHandler:
    """Execute one deletion mark through injected managed client capabilities.

    The handler only parses the mark and schedules the call. Locating a runtime,
    waiting for an in-flight restore, checking generation identity and reusing
    the shared sandbox cleanup all belong to ``ManagedAgentClient``.
    """

    def __init__(
        self,
        stop_instance: StopInstance | Any,
        *,
        stop_user_instances: StopUserInstances | None = None,
    ) -> None:
        owner = stop_instance
        if not callable(stop_instance):
            bound = getattr(owner, "stop_instance", None)
            if callable(bound):
                stop_instance = bound
                if stop_user_instances is None:
                    user_bound = getattr(owner, "stop_user_instances", None)
                    if callable(user_bound):
                        stop_user_instances = user_bound
            else:
                stop_instance = None
        self._stop_instance = stop_instance if callable(stop_instance) else None
        self._stop_user_instances = stop_user_instances

    async def __call__(self, mark: DeletionMark) -> bool:
        if not mark.username:
            logger.warning(
                "[InstanceStop] skip incomplete mark user_id=%s user_name=%s "
                "agent_type=%s instance_id=%s",
                mark.user_id,
                mark.username,
                mark.agent_type,
                mark.inst_id,
            )
            return False
        if mark.deletes_user:
            if not callable(self._stop_user_instances):
                logger.warning(
                    "[InstanceStop] stop_user_instances unavailable; skip mark "
                    "user_id=%s user_name=%s",
                    mark.user_id,
                    mark.username,
                )
                return False
            return bool(await self._stop_user_instances(mark.username))
        if not mark.agent_type or not mark.inst_id:
            logger.warning(
                "[InstanceStop] skip incomplete mark user_id=%s user_name=%s "
                "agent_type=%s instance_id=%s",
                mark.user_id,
                mark.username,
                mark.agent_type,
                mark.inst_id,
            )
            return False
        if not callable(self._stop_instance):
            logger.warning(
                "[InstanceStop] stop_instance unavailable; skip mark "
                "user_id=%s user_name=%s agent_type=%s instance_id=%s",
                mark.user_id,
                mark.username,
                mark.agent_type,
                mark.inst_id,
            )
            return False
        return bool(
            await self._stop_instance(mark.username, mark.agent_type, mark.inst_id)
        )


class InstanceStopDispatcher:
    """Run slow instance stops in background tasks with bounded retries."""

    def __init__(
        self,
        on_stop: StopHandler,
        *,
        max_attempts: int = 3,
        retry_delay: float = 1.0,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self._on_stop = on_stop
        self._max_attempts = int(max_attempts)
        self._retry_delay = max(0.0, float(retry_delay))
        self._tasks: dict[tuple[bytes, int], asyncio.Task[None]] = {}

    async def __call__(self, mark: DeletionMark) -> None:
        key = (mark.key, mark.revision)
        current = self._tasks.get(key)
        if current is not None and not current.done():
            return
        task = asyncio.create_task(
            self._run(mark),
            name=f"instance-stop-{mark.user_id[:8]}",
        )
        self._tasks[key] = task
        task.add_done_callback(lambda done, key=key: self._task_done(key, done))

    def _task_done(self, key: tuple[bytes, int], task: asyncio.Task[None]) -> None:
        if self._tasks.get(key) is task:
            self._tasks.pop(key, None)
        if not task.cancelled():
            error = task.exception()
            if error is not None:
                logger.error(
                    "[InstanceStop] background task failed: %s",
                    error,
                    exc_info=error,
                )

    async def _run(self, mark: DeletionMark) -> None:
        for attempt in range(1, self._max_attempts + 1):
            try:
                stopped = await self._on_stop(mark)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - one failed stop must not stop the dispatcher
                if attempt >= self._max_attempts:
                    logger.exception(
                        "[InstanceStop] stop failed user_id=%s user_name=%s "
                        "instance_id=%s agent_type=%s attempts=%s",
                        mark.user_id,
                        mark.username,
                        mark.inst_id,
                        mark.agent_type,
                        attempt,
                    )
                    return
                logger.warning(
                    "[InstanceStop] stop attempt %s/%s failed user_id=%s "
                    "user_name=%s instance_id=%s agent_type=%s; retry in %.1fs",
                    attempt,
                    self._max_attempts,
                    mark.user_id,
                    mark.username,
                    mark.inst_id,
                    mark.agent_type,
                    self._retry_delay,
                )
                await asyncio.sleep(self._retry_delay)
                continue
            if stopped:
                logger.info(
                    "[InstanceStop] stop processed user_id=%s user_name=%s "
                    "instance_id=%s agent_type=%s",
                    mark.user_id,
                    mark.username,
                    mark.inst_id,
                    mark.agent_type,
                )
            else:
                logger.info(
                    "[InstanceStop] mark retained user_id=%s user_name=%s "
                    "instance_id=%s agent_type=%s reason=not_matched",
                    mark.user_id,
                    mark.username,
                    mark.inst_id,
                    mark.agent_type,
                )
            return

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


__all__ = [
    "InstanceStopDispatcher",
    "InstanceStopHandler",
    "StopHandler",
    "StopInstance",
    "StopUserInstances",
]
