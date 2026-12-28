# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""配额策略变更后，Gateway 向已知 AgentServer 广播刷新；部分失败只重试失败目标。"""

from __future__ import annotations

import asyncio
import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, Request

from e2a.agent_models import AgentResponse

from agent_gateway.southbound.clients.base import AgentBroadcastResult


def _load_quota_routers():
    """导入 quota_routers，避开 manager_config 包初始化对可选 a2a extra 的依赖。"""
    root = Path(__file__).resolve().parents[4] / (
        "agent_gateway/enterprise/config/manager_config"
    )

    def _ensure_pkg(name: str, path: Path) -> None:
        if name in sys.modules:
            return
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(path)]
        pkg.__package__ = name
        sys.modules[name] = pkg

    _ensure_pkg("agent_gateway.enterprise.config.manager_config", root)
    _ensure_pkg("agent_gateway.enterprise.config.manager_config.routers", root / "routers")
    _ensure_pkg("agent_gateway.enterprise.config.manager_config.http", root / "http")
    return importlib.import_module(
        "agent_gateway.enterprise.config.manager_config.routers.quota_routers"
    )


quota_routers = _load_quota_routers()


def _ok_result(target: str) -> AgentBroadcastResult:
    return AgentBroadcastResult(
        target=target,
        ok=True,
        response=AgentResponse(
            request_id="r1",
            channel_id="gateway",
            ok=True,
            payload={"refreshed": True, "policy_count": 1},
        ),
    )


def _fail_result(target: str) -> AgentBroadcastResult:
    return AgentBroadcastResult(
        target=target,
        ok=True,
        response=AgentResponse(
            request_id="r1",
            channel_id="gateway",
            ok=True,
            payload={"refreshed": False, "policy_count": 0},
        ),
    )


def _request_with_client(client: Any) -> Request:
    app = FastAPI()
    app.state.manager_agent_channel = SimpleNamespace(agent_client=client)
    return Request(
        {
            "type": "http",
            "app": app,
            "headers": [],
            "method": "PUT",
            "path": "/api/v1/workspace-quota/policies",
        }
    )


@pytest.fixture
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(quota_routers, "_NOTIFY_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(quota_routers.asyncio, "sleep", AsyncMock())
    pending = list(quota_routers._NOTIFY_TASKS)
    for task in pending:
        task.cancel()
    quota_routers._NOTIFY_TASKS.clear()
    yield
    leftover = list(quota_routers._NOTIFY_TASKS)
    for task in leftover:
        task.cancel()
    quota_routers._NOTIFY_TASKS.clear()


@pytest.mark.asyncio
async def test_notify_refresh_succeeds_on_first_attempt(monkeypatch, no_retry_delay):
    client = SimpleNamespace()
    broadcast = AsyncMock(return_value=[_ok_result("http://as-1"), _ok_result("http://as-2")])
    monkeypatch.setattr(quota_routers, "broadcast_agent_request", broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(_request_with_client(client))

    assert broadcast.await_count == 1


@pytest.mark.asyncio
async def test_notify_refresh_retries_only_failed_targets(monkeypatch, no_retry_delay):
    client = SimpleNamespace()
    broadcast = AsyncMock(
        side_effect=[
            [_ok_result("http://as-1"), _fail_result("http://as-2")],
            [_ok_result("http://as-1"), _ok_result("http://as-2")],
        ]
    )
    monkeypatch.setattr(quota_routers, "broadcast_agent_request", broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(_request_with_client(client))

    assert broadcast.await_count == 2
    quota_routers.asyncio.sleep.assert_awaited()


@pytest.mark.asyncio
async def test_notify_refresh_exhausted_after_partial_failures(monkeypatch, no_retry_delay):
    client = SimpleNamespace()
    broadcast = AsyncMock(
        return_value=[_ok_result("http://as-1"), _fail_result("http://as-2")]
    )
    monkeypatch.setattr(quota_routers, "broadcast_agent_request", broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(_request_with_client(client))

    assert broadcast.await_count == quota_routers._NOTIFY_ATTEMPTS


@pytest.mark.asyncio
async def test_notify_refresh_skips_when_no_agent_client(monkeypatch, no_retry_delay):
    broadcast = AsyncMock()
    monkeypatch.setattr(quota_routers, "broadcast_agent_request", broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(None)

    broadcast.assert_not_awaited()


@pytest.mark.asyncio
async def test_notify_refresh_keeps_absent_failed_target(monkeypatch, no_retry_delay):
    client = SimpleNamespace()
    broadcast = AsyncMock(
        side_effect=[
            [_ok_result("http://as-1"), _fail_result("http://as-2")],
            [_ok_result("http://as-1")],
            [_ok_result("http://as-1")],
        ]
    )
    monkeypatch.setattr(quota_routers, "broadcast_agent_request", broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(_request_with_client(client))

    assert broadcast.await_count == quota_routers._NOTIFY_ATTEMPTS


@pytest.mark.asyncio
async def test_notify_refresh_background_retries_do_not_block_first_return(
    monkeypatch, no_retry_delay
):
    client = SimpleNamespace()
    broadcast = AsyncMock(return_value=[_fail_result("http://as-1")])
    monkeypatch.setattr(quota_routers, "broadcast_agent_request", broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(
        _request_with_client(client),
        background_retries=True,
    )

    assert broadcast.await_count == 1
    pending = list(quota_routers._NOTIFY_TASKS)
    assert pending
    await asyncio.gather(*pending)
    assert broadcast.await_count == quota_routers._NOTIFY_ATTEMPTS


@pytest.mark.asyncio
async def test_notify_refresh_uses_protocol_method(monkeypatch, no_retry_delay):
    client = SimpleNamespace()
    captured: list[Any] = []

    async def fake_broadcast(_client, envelope, timeout=None):
        captured.append(envelope)
        return [_ok_result("http://as-1")]

    monkeypatch.setattr(quota_routers, "broadcast_agent_request", fake_broadcast)

    await quota_routers.notify_workspace_quota_policy_refresh(_request_with_client(client))

    assert captured[0].method == "workspace.quota_policy.refresh"
    assert quota_routers._REFRESH_METHOD == "workspace.quota_policy.refresh"
