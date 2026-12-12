# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Deployment configuration and recovery of the enterprise polling loop."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.config_poll import scheduler as poll


@pytest.fixture
def enterprise(monkeypatch):
    monkeypatch.setattr(poll, "is_enterprise", lambda: True)
    monkeypatch.delenv("GATEWAY_CONFIG_POLL_ENABLED", raising=False)
    monkeypatch.delenv("GATEWAY_CONFIG_POLL_INTERVAL_SECONDS", raising=False)

    def configure(**settings):
        monkeypatch.setattr(poll, "get_config", lambda: {"gateway": {"config_poll": settings}})

    return configure


@pytest.mark.parametrize("override, configured, expected", [
    (" OFF ", True, False),
    ("yes", False, True),
    (" ", False, False),
    (None, True, True),
])
def test_enterprise_enablement_precedence(enterprise, monkeypatch, override, configured, expected):
    enterprise(enabled=configured)
    if override is not None:
        monkeypatch.setenv("GATEWAY_CONFIG_POLL_ENABLED", override)
    assert poll.config_poll_enabled() is expected


async def test_personal_edition_never_polls_even_with_explicit_env(monkeypatch):
    monkeypatch.setattr(poll, "is_enterprise", lambda: False)
    monkeypatch.setenv("GATEWAY_CONFIG_POLL_ENABLED", "true")
    sync = AsyncMock()
    monkeypatch.setattr(poll, "ConfigPollSyncer", lambda: SimpleNamespace(run_once=sync))
    scheduler = poll.ConfigPollScheduler(interval_seconds=1)
    try:
        await scheduler.start()
        await asyncio.sleep(0)
        sync.assert_not_awaited()
    finally:
        await scheduler.stop()


@pytest.mark.parametrize("override, interval, expected", [
    ("2.5", 9, 2.5),
    ("", 3.5, 3.5),
    (None, 0.25, 1.0),
    (None, None, 10.0),
])
def test_effective_poll_interval(enterprise, monkeypatch, override, interval, expected):
    enterprise(interval_seconds=interval)
    if override is not None:
        monkeypatch.setenv("GATEWAY_CONFIG_POLL_INTERVAL_SECONDS", override)
    assert poll.config_poll_interval_seconds() == expected


async def test_failed_iteration_waits_then_recovers_and_stop_cancels_sync(monkeypatch):
    waiting = asyncio.Event()
    resume = asyncio.Event()
    recovered = asyncio.Event()
    cancelled = asyncio.Event()
    attempts = []
    delays = []

    async def sync():
        attempts.append(asyncio.current_task())
        if len(attempts) == 1:
            raise RuntimeError("store unavailable")
        recovered.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    async def sleep(seconds):
        delays.append(seconds)
        waiting.set()
        await resume.wait()

    monkeypatch.setattr(poll, "ConfigPollSyncer", lambda: SimpleNamespace(run_once=sync))
    monkeypatch.setattr(poll, "asyncio", SimpleNamespace(
        Lock=asyncio.Lock, create_task=asyncio.create_task,
        CancelledError=asyncio.CancelledError, sleep=sleep,
    ))
    scheduler = poll.ConfigPollScheduler(enabled=True, interval_seconds=2.5)
    try:
        async with asyncio.timeout(5):
            await scheduler.start()
            await waiting.wait()
            assert len(attempts) == 1
            assert delays == [2.5]
            await scheduler.start()
            resume.set()
            await recovered.wait()
            await scheduler.stop()
        assert cancelled.is_set()
        assert len(attempts) == 2
        assert attempts[0] is attempts[1]
    finally:
        await scheduler.stop()
