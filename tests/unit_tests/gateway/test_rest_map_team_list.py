# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""team.list 南向路由：目录态走 GET /teams，会话态按 params.session_id 分路。"""

from __future__ import annotations

import pytest
from e2a.models import E2AEnvelope

from agent_gateway.southbound.data.rest_map import (
    assemble_rest_request,
    declared_http_routes,
)


@pytest.mark.parametrize("affinity", ["shared_user_demo", "webhttp_abcdef123456"])
def test_team_list_catalog_ignores_envelope_affinity_session(affinity: str) -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="team.list",
            session_id=affinity,
            params={"user_id": "demo-user", "group_id": "demo-group", "bot_id": "b"},
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://agentserver.test:8766/api/v1/teams"
    assert sent.query is not None
    assert "session_id" not in sent.query
    assert "X-Session-Id" not in sent.headers

    routes = declared_http_routes()
    assert ("team.list", "GET", "/teams") in routes
    assert ("team.list", "GET", "/sessions/{session_id}/teams") in routes


@pytest.mark.parametrize("blank", ["", "   "])
def test_team_list_catalog_drops_blank_business_session_id(blank: str) -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="team.list",
            session_id="shared_user_demo",
            params={"session_id": blank},
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://agentserver.test:8766/api/v1/teams"
    assert sent.query is None
    assert "X-Session-Id" not in sent.headers


def test_team_list_session_selector_uses_params_session_id() -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="web",
            method="team.list",
            session_id="shared_user_demo",
            params={"session_id": "web_abc"},
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == "GET"
    assert sent.url == "http://agentserver.test:8766/api/v1/sessions/web_abc/teams"
    assert sent.query is None


def test_non_placeholder_route_still_backfills_envelope_session_id() -> None:
    sent = assemble_rest_request(
        E2AEnvelope(
            request_id="req-1",
            channel="cron",
            method="chat.send",
            session_id="sess-1",
            params={"query": "hi"},
        ),
        base_url="http://agentserver.test:8766",
    )
    assert sent.verb == "POST"
    assert sent.url == "http://agentserver.test:8766/api/v1/chat/completions"
    assert sent.json_body is not None
    assert sent.json_body["session_id"] == "sess-1"
    assert sent.headers.get("X-Session-Id") == "sess-1"
