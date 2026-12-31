# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Existing connection retry and listener-readiness policy."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from agent_gateway.application._shutdown import run_shutdown

logger = logging.getLogger("gateway")
_DEFAULT_WEB_READY_TIMEOUT_SECONDS = 40.0
_WEB_READY_TIMEOUT_ENV = "GATEWAY_WEB_READY_TIMEOUT_SECONDS"


def _resolve_web_ready_timeout_seconds(timeout: float | None = None) -> float:
    """Resolve the listener-readiness budget, defaulting to the cold-start budget."""
    if timeout is not None:
        return timeout
    raw = (os.getenv(_WEB_READY_TIMEOUT_ENV) or "").strip()
    if not raw:
        return _DEFAULT_WEB_READY_TIMEOUT_SECONDS
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            "[App] invalid %s=%s; using %.0fs WebChannel readiness timeout",
            _WEB_READY_TIMEOUT_ENV,
            raw,
            _DEFAULT_WEB_READY_TIMEOUT_SECONDS,
        )
        return _DEFAULT_WEB_READY_TIMEOUT_SECONDS
    if value < 0:
        logger.warning(
            "[App] negative %s=%s; using %.0fs WebChannel readiness timeout",
            _WEB_READY_TIMEOUT_ENV,
            raw,
            _DEFAULT_WEB_READY_TIMEOUT_SECONDS,
        )
        return _DEFAULT_WEB_READY_TIMEOUT_SECONDS
    return value

async def _connect_with_retry(
        client,
        uri: str,
        *,
        max_retries: int = 20,
        interval: float = 3.0,
) -> None:
    """连接 AgentServer, 失败重试.

    相比固定 3s 间隔: 先做轻量 TCP 端口探测, 端口通了再 ws 握手, 避免 AgentServer
    尚未 listen 时反复走完整 WS 握手; 重试间隔改为指数退避 (0.2s 起, 翻倍至上限
    ``interval``), 让 AgentServer 一旦 listen 即在亚秒级连上, 而非硬等下一个 3s 节拍.
    """
    import socket as _socket
    from urllib.parse import urlparse as _urlparse

    parsed = _urlparse(uri)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "wss" else 80)

    def _tcp_ready(timeout: float = 0.5) -> bool:
        try:
            with _socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    # Desktop always connects to a loopback AgentServer it has just spawned.
    # Use a short local probe cadence there; retain the existing conservative
    # exponential backoff for remote AgentServer deployments.
    local_agent = host in {"127.0.0.1", "localhost", "::1"}
    backoff = 0.05 if local_agent else 0.2
    max_backoff = min(interval, 0.25) if local_agent else interval
    if local_agent:
        # Allow roughly 60s for the local AgentServer to start at a 0.25s cadence.
        max_retries = max(max_retries, 240)
    for attempt in range(1, max_retries + 1):
        # DNS 和 TCP 连接均可能阻塞。即使首连任务被取消，也由探测线程关闭套接字。
        if not await asyncio.to_thread(_tcp_ready, timeout=0.05 if local_agent else 0.5):
            if attempt >= max_retries:
                logger.error(
                    "[App] connect AgentServer failed after %d tries: port %s not listening  uri=%s",
                    attempt, port, uri,
                )
                raise ConnectionRefusedError(f"AgentServer port {port} not listening")
            logger.info(
                "[App] AgentServer port %s not listening yet (%d/%d), retry in %.2fs...",
                port, attempt, max_retries, backoff,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, max_backoff)
            continue
        try:
            await client.connect(uri)
            logger.info("[App] connected to AgentServer: %s", uri)
            return
        except Exception as exc:  # noqa: BLE001
            if attempt >= max_retries:
                logger.error(
                    "[App] connect AgentServer failed after %d tries: %s  last=%s",
                    attempt,
                    uri,
                    exc,
                )
                raise
            logger.warning(
                "[App] connect AgentServer failed (%d/%d): %s  retry in %.2fs...",
                attempt,
                max_retries,
                exc,
                backoff,
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, max_backoff)


async def _wait_for_web_channel_listening(
    channel: Any,
    task: asyncio.Task[None],
    *,
    timeout: float | None = None,
) -> None:
    """Wait until WebChannel has actually bound its listening socket.

    Scheduling ``WebChannel.start`` does not imply listening readiness. Use
    its public listener boundary before the potentially expensive channel
    config pass; Desktop and the static proxy rely on that port at cold start.
    """
    timeout = _resolve_web_ready_timeout_seconds(timeout)
    ready = asyncio.create_task(channel.wait_ready(), name="web-channel-ready")
    try:
        done, _ = await asyncio.wait({ready, task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            task.result()
            raise RuntimeError("WebChannel stopped before it began listening")
        if ready not in done:
            raise TimeoutError(f"WebChannel did not bind its listening socket within {timeout:.0f}s")
        ready.result()
        logger.info(
            "[App] WebChannel listening: %s://%s:%s%s",
            "wss" if getattr(channel.config, "ssl_context", None) is not None else "ws",
            channel.config.host,
            channel.config.port,
            channel.config.path,
        )
    except BaseException as exc:
        # Success already consumed ready.result(). A late cancellation during
        # rollback must not interrupt the waiter or replace the startup error.
        ready.cancel()

        async def join_ready() -> None:
            await asyncio.gather(ready, return_exceptions=True)

        await run_shutdown((("web readiness", join_ready),), primary=exc)
        raise


async def _stop_web_runtime(
    web_channel: Any,
    web_task: asyncio.Task[None] | None,
) -> None:
    """Stop the Web channel before its long-running start task exits.

    Stopping the channel can make a still-starting task fail with its own
    ``RuntimeError``. That error must not replace a primary startup failure such
    as a readiness timeout originating in the caller, so only cancel a task that
    is still running and consume the result without re-raising it.
    """
    try:
        if web_channel is not None:
            await web_channel.stop()
    finally:
        if web_task is not None:
            if not web_task.done():
                web_task.cancel()
            await asyncio.gather(web_task, return_exceptions=True)
