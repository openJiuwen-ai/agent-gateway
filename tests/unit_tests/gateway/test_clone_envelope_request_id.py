# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""广播克隆信封时保留原 request_id 前缀，同时保证每个目标 ID 唯一。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from e2a.agent_models import AgentResponse, AgentResponseChunk
from e2a.models import E2AEnvelope

from agent_gateway.southbound.clients.base import (
    AgentServerClient,
    broadcast_agent_request,
    clone_envelope,
)


def _envelope(request_id: str | None = "quota-refresh-abc123def456") -> E2AEnvelope:
    return E2AEnvelope(
        request_id=request_id,
        channel="gateway",
        method="workspace.quota_policy.refresh",
        params={},
    )


def test_clone_envelope_keeps_original_request_id_prefix():
    original = _envelope()
    first = clone_envelope(original)
    second = clone_envelope(original)

    assert original.request_id == "quota-refresh-abc123def456"
    assert first.request_id.startswith("quota-refresh-abc123def456-")
    assert second.request_id.startswith("quota-refresh-abc123def456-")
    assert first.request_id != second.request_id
    assert first.request_id != original.request_id
    assert first is not original
    assert first.params is not original.params


def test_clone_envelope_honors_explicit_request_id():
    cloned = clone_envelope(_envelope(), request_id="explicit-id")
    assert cloned.request_id == "explicit-id"


def test_clone_envelope_generates_id_when_original_missing():
    cloned = clone_envelope(_envelope(request_id=None))
    assert cloned.request_id
    assert len(cloned.request_id) == 32


class _StubClient(AgentServerClient):
    def __init__(self) -> None:
        self.sent: list[E2AEnvelope] = []

    async def connect(self, uri: str) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    def set_or_update_server_config(
        self,
        *,
        config: dict[str, Any],
        env: dict[str, str] | None = None,
    ) -> None:
        return None

    async def send_request(
        self,
        envelope: E2AEnvelope,
        *,
        timeout: float | None = None,
    ) -> AgentResponse:
        self.sent.append(envelope)
        return AgentResponse(
            request_id=str(envelope.request_id or ""),
            channel_id="gateway",
            ok=True,
            payload={"refreshed": True},
        )

    async def send_request_stream(
        self, envelope: E2AEnvelope
    ) -> AsyncIterator[AgentResponseChunk]:
        if False:
            yield AgentResponseChunk(request_id="", channel_id="gateway", payload={})


@pytest.mark.asyncio
async def test_default_broadcast_clone_keeps_request_id_prefix():
    client = _StubClient()
    results = await client.broadcast_request(_envelope())

    assert len(client.sent) == 1
    assert client.sent[0].request_id.startswith("quota-refresh-abc123def456-")
    assert results[0].ok is True


@pytest.mark.asyncio
async def test_legacy_broadcast_fallback_clone_keeps_request_id_prefix():
    sent: list[E2AEnvelope] = []

    class _LegacyClient:
        async def send_request(self, envelope: E2AEnvelope, timeout: float | None = None):
            sent.append(envelope)
            return AgentResponse(
                request_id=str(envelope.request_id or ""),
                channel_id="gateway",
                ok=True,
                payload={"refreshed": True},
            )

    results = await broadcast_agent_request(_LegacyClient(), _envelope())

    assert len(sent) == 1
    assert sent[0].request_id.startswith("quota-refresh-abc123def456-")
    assert results[0].ok is True
