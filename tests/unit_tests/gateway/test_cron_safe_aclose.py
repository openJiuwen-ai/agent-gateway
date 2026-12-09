"""Unit tests for CronSchedulerService stream_gen best-effort aclose logging."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from agent_gateway.cron.scheduler import _safe_aclose


@pytest.mark.asyncio
async def test_safe_aclose_success_does_not_log(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = MagicMock()
    stream.aclose = AsyncMock(return_value=None)
    warning = MagicMock()
    monkeypatch.setattr(
        "agent_gateway.cron.scheduler.logger.warning",
        warning,
    )

    await _safe_aclose(stream, request_id="cron-1")

    stream.aclose.assert_awaited_once_with()
    warning.assert_not_called()


@pytest.mark.asyncio
async def test_safe_aclose_logs_failure_with_request_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stream = MagicMock()
    stream.aclose = AsyncMock(side_effect=RuntimeError("boom"))
    warning = MagicMock()
    monkeypatch.setattr(
        "agent_gateway.cron.scheduler.logger.warning",
        warning,
    )

    await _safe_aclose(stream, request_id="cron-42")

    stream.aclose.assert_awaited_once_with()
    warning.assert_called_once()
    args, kwargs = warning.call_args
    assert "stream_gen.aclose failed" in args[0]
    assert args[1] == "cron-42"
    assert kwargs.get("exc_info") is True


@pytest.mark.asyncio
async def test_safe_aclose_none_and_missing_aclose_are_noop() -> None:
    await _safe_aclose(None, request_id="x")
    await _safe_aclose(object(), request_id="y")
