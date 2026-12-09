# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.enterprise.capabilities.a2a_manager.outbound.models import (
    A2ACompatibleInterface,
    A2AOutboundAgent,
    A2AOutboundAvailability,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.repository import (
    A2A_OUTBOUND_AGENT_STORE_NAME,
    A2A_OUTBOUND_DISPATCH_STORE_NAME,
    A2AOutboundRepository,
)
from agent_gateway.storage.backends.file_persistent import FilePersistentBackend
from agent_gateway.storage.registry.store_registry import FileLayout, StoreLayout, StoreRegistry


@pytest.fixture
def store(tmp_path):
    layouts = StoreRegistry()
    for name, key in (
        (A2A_OUTBOUND_AGENT_STORE_NAME, "agent_id"),
        (A2A_OUTBOUND_DISPATCH_STORE_NAME, "dispatch_id"),
    ):
        layout = FileLayout(
            path=str(tmp_path / f"{key}.json"), format="json", key_fields=(key,),
        )
        layouts.register(name, StoreLayout(file=layout))
    return FilePersistentBackend(registry=layouts)


@pytest.fixture
def repository(store):
    return A2AOutboundRepository(store)


@pytest.fixture
def agent_factory():
    def make_agent(agent_id="agent-1", **overrides):
        values = {
            "agent_id": agent_id,
            "display_name": agent_id,
            "source_url": "https://example.test",
            "card_path": "/.well-known/agent-card.json",
            "card_fingerprint": "fingerprint",
            "card_revision": 1,
            "agent_card": {},
            "selected_interface": A2ACompatibleInterface(
                "JSONRPC", "1.0", "https://example.test/rpc",
            ),
            "enabled": True,
            "availability": A2AOutboundAvailability.AVAILABLE,
            "credential_ref": None,
            "connect_timeout_seconds": 2.0,
            "sync_wait_seconds": 15.0,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
        }
        return A2AOutboundAgent(**(values | overrides))

    return make_agent
