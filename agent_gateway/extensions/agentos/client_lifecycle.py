# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared lazy client and background watcher lifecycle for AgentOS etcd."""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

from agent_gateway.common.etcd.client import (
    EtcdError,
    EtcdJsonClient,
    EtcdKv,
    EtcdWatchReconciled,
    etcd_ssl_context,
)

_CONNECT_INITIAL_DELAY = 2.0
_CONNECT_MAX_DELAY = 60.0
DEFAULT_FETCH_TIMEOUT = 10.0


def normalize_etcd_endpoints(etcd_endpoints: list[str]) -> list[str]:
    """Strip whitespace and drop empty etcd endpoint entries."""
    return [str(item).strip() for item in etcd_endpoints if str(item).strip()]


class EtcdClientLifecycle:
    """Own one lazily-created etcd client and close it idempotently."""

    def __init__(
        self,
        *,
        etcd_endpoints: list[str],
        fetch_timeout_seconds: float = DEFAULT_FETCH_TIMEOUT,
        etcd_client_factory: Callable[..., EtcdJsonClient] | None = None,
        ssl_context: ssl.SSLContext | None = None,
    ) -> None:
        self._endpoints = normalize_etcd_endpoints(etcd_endpoints)
        self._timeout = float(fetch_timeout_seconds)
        self._factory = etcd_client_factory or partial(
            EtcdJsonClient, ssl_context=ssl_context
        )
        self._client: EtcdJsonClient | None = None

    @property
    def enabled(self) -> bool:
        """False when no endpoint is configured; the caller then skips watching."""
        return bool(self._endpoints)

    def _ensure_client(self) -> EtcdJsonClient:
        if self._client is None:
            self._client = self._factory(self._endpoints, timeout=self._timeout)
        return self._client

    async def _watch_with_retry(
        self,
        *,
        refresh: Callable[[], Awaitable[tuple[bytes, int]]],
        on_batch: Callable[[bytes, list[EtcdKv]], Awaitable[object] | None],
        logger: logging.Logger,
        tag: str,
    ) -> None:
        """Refresh on each connection, then watch from the next revision.

        on_batch must be synchronous: return None for unrelated keys or an
        awaitable for accepted events. An async def would always return a
        coroutine and reset backoff even for an unrelated batch. Acceptance
        resets backoff before delivery, even if that delivery fails.
        """
        delay = _CONNECT_INITIAL_DELAY
        while True:
            try:
                if not self.enabled:
                    raise EtcdError("etcd endpoints are empty")
                prefix, revision = await refresh()
                async for events in self._ensure_client().watch_prefix(
                    prefix, start_revision=revision + 1 if revision > 0 else None
                ):
                    delivery = on_batch(prefix, events)
                    if delivery is not None:
                        delay = _CONNECT_INITIAL_DELAY
                        await delivery
                raise EtcdError("etcd watch stream ended")
            except EtcdWatchReconciled:
                # A scheduled full re-read is not a connection failure.
                delay = _CONNECT_INITIAL_DELAY
            except Exception as exc:  # noqa: BLE001 - keep the watcher alive
                logger.warning("[%s] watch/connect retry in %.1fs: %s", tag, delay, exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, _CONNECT_MAX_DELAY)

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()


class EtcdWatcherServiceBase:
    """Own one background etcd watcher task with TLS validation and stop cleanup."""

    _log_tag = "EtcdWatcher"
    _task_name = "etcd-watcher"

    def __init__(
        self,
        *,
        etcd_endpoints: list[str],
        logger: logging.Logger,
    ) -> None:
        self._endpoints = normalize_etcd_endpoints(etcd_endpoints)
        # Built during construction so invalid etcd TLS settings fail fast at
        # Gateway startup instead of inside the background watcher task.
        self._ssl_context = etcd_ssl_context(self._endpoints)
        self._logger = logger
        self._task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return bool(self._endpoints)

    def _build_watch_coro(self) -> Awaitable[Any]:
        raise NotImplementedError

    async def start(self) -> None:
        if self._task is not None:
            return
        if not self._endpoints:
            self._logger.info(
                "[%s] disabled: no etcd endpoints configured", self._log_tag
            )
            return

        self._task = asyncio.create_task(
            self._build_watch_coro(),
            name=self._task_name,
        )
        self._logger.info(
            "[%s] watcher started endpoints=%s", self._log_tag, self._endpoints
        )

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    def _clear_current_task(self) -> None:
        if self._task is asyncio.current_task():
            self._task = None


__all__ = [
    "EtcdClientLifecycle",
    "EtcdWatcherServiceBase",
    "normalize_etcd_endpoints",
]
