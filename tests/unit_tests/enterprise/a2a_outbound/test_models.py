# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.enterprise.capabilities.a2a_manager.outbound.credentials import (
    A2AOutboundCredentialStore,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.errors import (
    A2AOutboundError,
    A2AOutboundErrorCode,
)
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.models import A2AOutboundAgent
from agent_gateway.enterprise.capabilities.a2a_manager.outbound.repository import (
    A2A_OUTBOUND_AGENT_STORE_NAME,
)


@pytest.mark.parametrize(
    "invalid_fields",
    [
        {"display_name": " "},
        {"card_revision": 0},
        {"connect_timeout_seconds": 0},
        {"sync_wait_seconds": -1},
        {"network_policy": {"allow_private_network": "false"}},
        {"credential_ref": A2AOutboundCredentialStore.reference_for("different-agent")},
    ],
)
async def test_invalid_registration_is_rejected_without_persisting(
    repository, agent_factory, invalid_fields,
):
    with pytest.raises(A2AOutboundError) as error:
        await repository.create_agent(agent_factory(**invalid_fields))
    assert error.value.code is A2AOutboundErrorCode.STORE_INVALID
    assert await repository.list_agents() == []


def test_agent_record_without_network_policy_remains_readable(agent_factory):
    record = agent_factory().to_record()
    record.pop("network_policy")
    recovered = A2AOutboundAgent.from_record(record)
    assert recovered.network_policy is None
    assert recovered.agent_id == record["agent_id"]
    assert recovered.selected_interface.url == record["selected_interface"]["url"]


async def test_persisted_card_redacts_values_but_preserves_auth_scheme(
    repository, store, agent_factory,
):
    ref = A2AOutboundCredentialStore.reference_for("agent-1")
    auth_scheme = {"name": "X-Example-Key", "location": "header"}
    original_card = {
        "name": "Sample",
        "securitySchemes": {"sample": {"apiKeySecurityScheme": auth_scheme}},
        "metadata": {"entries": [{"accessToken": "opaque-test-value", "label": "keep"}]},
    }
    original = agent_factory(
        credential_ref=ref, agent_card=original_card,
        pending_revision={"metadata": {"clientSecret": "opaque-revision-value"}},
    )
    saved = await repository.create_agent(original)
    record = await store.get(A2A_OUTBOUND_AGENT_STORE_NAME, {"agent_id": "agent-1"})
    assert record["credential_ref"] == ref
    assert record["agent_card"]["securitySchemes"]["sample"] == {
        "apiKeySecurityScheme": auth_scheme,
    }
    assert record["agent_card"]["metadata"] == {
        "entries": [{"accessToken": "******", "label": "keep"}],
    }
    assert record["pending_revision"]["metadata"] == {"clientSecret": "******"}
    public = saved.public_dict()
    assert public["has_credential"] is True
    assert "credential_ref" not in public
    assert original_card["metadata"]["entries"][0]["accessToken"] == "opaque-test-value"
