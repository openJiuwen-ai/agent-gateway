# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""A2A black-box contract baseline using the independent AgentServer stub."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from testcases_support.process import free_port
from tests._support.contract_snapshot import assert_contract_baseline


def test_a2a_agent_card_and_chat_contract(
    monkeypatch: pytest.MonkeyPatch, gateway_factory, stub_agent_server
) -> None:
    pytest.importorskip("a2a.types")
    port = free_port()
    monkeypatch.setenv("A2A_SERVER_ENABLED", "true")
    monkeypatch.setenv("A2A_SERVER_PORT", str(port))
    monkeypatch.setenv("A2A_SERVER_APP_NAME", "Contract Gateway")
    gateway = gateway_factory(stub_agent_server.url)
    card_url = f"http://127.0.0.1:{port}/.well-known/agent-card.json"

    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10) as client:
        deadline = time.monotonic() + 10
        while True:
            try:
                response = client.get("/.well-known/agent-card.json")
                response.raise_for_status()
                break
            except httpx.HTTPError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)

        card = response.json()
        assert card["name"] == "Contract Gateway"
        assert card["supportedInterfaces"][0]["url"] == f"http://127.0.0.1:{port}/a2a"
        assert_contract_baseline(
            "a2a_agent_card",
            {**card, "supportedInterfaces": [{**card["supportedInterfaces"][0], "url": "http://<gateway>/a2a"}]},
        )

        request = {
            "jsonrpc": "2.0",
            "id": "a2a-st-1",
            "method": "SendStreamingMessage",
            "params": {
                "message": {
                    "messageId": "a2a-message-1",
                    "role": "ROLE_USER",
                    "parts": [{"text": "stub-hello"}],
                }
            },
        }
        with client.stream(
            "POST", "/a2a", json=request,
            headers={"Accept": "text/event-stream", "A2A-Version": "1.0"},
        ) as stream:
            assert stream.status_code == 200
            text = "".join(stream.iter_text())
        events = [
            json.loads(line.removeprefix("data: "))
            for line in text.splitlines()
            if line.startswith("data: ")
        ]
        assert "stub-hello" in text
        assert_contract_baseline("a2a_chat_stream", events)
        assert gateway.proc.poll() is None
