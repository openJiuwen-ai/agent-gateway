# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Management Hub catalog routing, filtering and degradation in Gateway."""

import errno
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from e2a.message import ReqMethod

pytest.importorskip("a2a", reason="a2a-sdk is an optional extra (pyproject a2a group); skip when not installed")

from agent_gateway.enterprise.config.manager_config.routers.application_config_routers import (
    application_config_router,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("hub_failed", [False, True])
async def test_catalog_gateway_rpc_without_session_or_agent(hub_failed):
    payload = (
        {"items": [], "error": "Hub down"}
        if hub_failed
        else {
            "items": [
                {"kind": "agent_template", "id": "asset-a"},
                {"kind": "agent_group", "id": "32c223d69b834c35b40bc3935c6f9f67"},
            ],
            "error": "",
        }
    )
    send_request = AsyncMock(
        return_value=SimpleNamespace(ok=True, payload=payload)
    )
    gateway = FastAPI()
    gateway.state.manager_agent_channel = SimpleNamespace(
        agent_client=SimpleNamespace(send_request=send_request)
    )
    gateway.include_router(application_config_router, prefix="/api/v1")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway), base_url="http://gateway"
    ) as web:
        response = await web.get("/api/v1/package-allowlists/catalog")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 200
    assert body["data"]["error"] == payload["error"]
    assert body["data"]["items"] == (
        [] if hub_failed else [{"kind": "agent_template", "id": "asset-a"}]
    )
    send_request.assert_awaited_once()
    envelope = send_request.await_args.args[0]
    assert envelope.method == ReqMethod.HUB_EXPERT_PACKAGES_CATALOG.value
    assert envelope.params == {}
    assert envelope.session_id is None
    assert envelope.user_id is None
    assert envelope.agent_ref is None
    assert envelope.channel == "gateway"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["missing", "offline", "disconnected"])
async def test_catalog_server_unavailable_keeps_management_response(state):
    gateway = FastAPI()
    if state != "missing":
        client = SimpleNamespace(
            server_ready=state != "offline",
            send_request=AsyncMock(side_effect=ConnectionError("Server disconnected")),
        )
        gateway.state.manager_agent_channel = SimpleNamespace(
            agent_client=lambda: client
        )
    gateway.include_router(application_config_router, prefix="/api/v1")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway), base_url="http://gateway"
    ) as web:
        response = await web.get("/api/v1/package-allowlists/catalog")
    assert response.status_code == 200
    assert response.json()["data"]["items"] == []
    assert response.json()["data"]["error"]


def test_hub_catalog_method_available_without_application_imports():
    """A standalone Gateway can use the pinned protocol without Server shims."""
    script = (
        "import sys; "
        "from e2a.message import ReqMethod; "
        "assert ReqMethod('hub.expert_packages.catalog') is ReqMethod.HUB_EXPERT_PACKAGES_CATALOG; "
        "assert not any(name.split('.')[0] in ('jiuwenswarm', 'gateway', 'agent_gateway') "
        "for name in sys.modules)"
    )
    subprocess.run([sys.executable, "-I", "-c", script], check=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rejection", "public_reason"),
    [
        (None, None),
        ("authenticated TLS peer certificate is missing", "authenticated TLS peer certificate is missing"),
        ("cannot read /internal/test-profile/tls.crt", "link authorization failed"),
    ],
    ids=["authorized", "known-rejection", "sanitized-rejection"],
)
async def test_catalog_keeps_manager_link_authorization(monkeypatch, caplog, rejection, public_reason):
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfileError

    from agent_gateway.enterprise.config.manager_config.http import app as manager_app

    authorize = Mock()
    authorized = rejection is None
    if not authorized:
        authorize.side_effect = LinkProfileError(rejection)

    profile = SimpleNamespace(authorize=authorize)
    monkeypatch.setattr(manager_app, "is_enterprise", lambda: True)
    send_request = AsyncMock(return_value=SimpleNamespace(ok=True, payload={"items": [], "error": ""}))
    gateway = FastAPI()
    gateway.state.manager_agent_channel = SimpleNamespace(agent_client=SimpleNamespace(send_request=send_request))
    assert manager_app.register_manager_config_routes(gateway, link_profile=profile)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="http://gateway") as web:
        response = await web.get("/api/v1/package-allowlists/catalog")
        assert response.status_code == (200 if authorized else 403)
        expected_roles = {("GET", "/api/v1/package-allowlists/catalog"): "manager"}
        if authorized:
            # The compatibility catalogue does not restore the removed cluster allowlist writes.
            assert (await web.put("/api/v1/package-allowlists", json={})).status_code == 404
            assert (await web.delete("/api/v1/package-allowlists")).status_code == 404
            expected_roles[("PUT", "/api/v1/package-allowlists")] = "web-server"
            expected_roles[("DELETE", "/api/v1/package-allowlists")] = "web-server"
        else:
            assert response.json() == {
                "ok": False,
                "error": {"code": "LINK_BINDING_MISMATCH", "message": public_reason},
            }
            assert f"rejected link binding: {public_reason}" in caplog.messages
            if rejection != public_reason:
                assert rejection not in response.text
                assert rejection not in caplog.text

    # Stream guards may recheck authorization as response frames are sent.
    request_roles = {
        (call.args[0]["method"], call.args[0]["path"]): call.kwargs["gateway_peer_role"]
        for call in authorize.call_args_list
    }
    assert request_roles == expected_roles
    assert send_request.await_count == (1 if authorized else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reject_at_start", "request_id", "logged_request_id"),
    [(True, "req-link-test", "req-link-test"), (False, "invalid request id", "-")],
    ids=["initial-rejection", "stream-revocation"],
)
async def test_link_rejection_logs_safe_certificate_diagnostics(
    monkeypatch, caplog, reject_at_start, request_id, logged_request_id,
):
    from openjiuwen_runtime.foundation.security.link_profile import LinkProfileError

    from agent_gateway.enterprise.config.manager_config.http import app as manager_app

    reject = reject_at_start

    def authorize(scope, headers, *, gateway_peer_role):
        if reject:
            error = PermissionError(errno.EACCES, "private error detail", "/internal/test-profile/tls.crt")
            raise LinkProfileError("link TLS material cannot be read") from error

    gateway = FastAPI()
    monkeypatch.setattr(manager_app, "is_enterprise", lambda: True)
    manager_app.register_manager_config_routes(gateway, link_profile=SimpleNamespace(authorize=authorize))

    @gateway.get("/stream")
    async def stream():
        async def frames():
            nonlocal reject
            yield b"data: before\n\n"
            reject = True
            yield b"data: after\n\n"

        return StreamingResponse(frames(), media_type="text/event-stream")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway), base_url="http://gateway") as web:
        response = await web.get(
            "/stream", headers={"X-Request-ID": request_id, "Authorization": "Bearer test-secret"},
        )

    if reject_at_start:
        assert response.status_code == 403
        assert response.json()["error"]["message"] == "link authorization failed"
    else:
        assert response.status_code == 200
        assert response.content == b"data: before\n\n"

    diagnostic_logs = [record.getMessage() for record in caplog.records if record.name == "gateway.mtls"]
    assert diagnostic_logs == [
        f"mTLS link rejected request_id={logged_request_id} role=gateway "
        "reason=certificate_read_failed file=tls.crt error=PermissionError",
    ]
    for private_value in ("/internal/test-profile", "private error detail", "test-secret"):
        assert private_value not in caplog.text
        assert private_value not in response.text
    if logged_request_id != request_id:
        assert request_id not in caplog.text
