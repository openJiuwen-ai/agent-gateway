# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Web skill import preserves RPC error details and classifies input failures."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agent_gateway.channel_manager.web import web_http_routes


@pytest.mark.parametrize(
    ("code", "status"),
    [("SKILL_INVALID_METADATA", 400), ("SKILL_INVALID_PACKAGE", 400), ("UNKNOWN_ERROR", 500)],
)
def test_import_local_error_response(monkeypatch, code, status):
    details = {"detail_key": "skills.errors.frontmatterMissingHeader"}
    frame = {"ok": False, "code": code, "error": "invalid skill", "payload": details}
    outbound = SimpleNamespace(wait_response=AsyncMock(return_value=frame))
    dispatch = AsyncMock(return_value=(outbound, "req-import", "session"))
    monkeypatch.setattr(web_http_routes, "dispatch_http_request", dispatch)
    app = FastAPI()
    channel = SimpleNamespace(unregister_request_outbound=AsyncMock())
    web_http_routes.register_web_http_api_routes(app, channel, enterprise=True)

    with TestClient(app) as client:
        response = client.post("/api/v1/skills/actions/import-local", json={"path": "demo.skill"})

    assert dispatch.await_args.kwargs["method"] == "skills.import_local"
    assert response.status_code == status
    assert response.headers["x-request-id"] == "req-import"
    assert response.json() == {
        "request_id": "req-import",
        "ok": False,
        "error": {"code": code, "message": "invalid skill", "details": details},
        "metadata": {"rpc_method": "skills.import_local", "transport": "web-http"},
    }
