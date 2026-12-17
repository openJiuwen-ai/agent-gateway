# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""企业版用户面的另外两组 HTTP 入口：企业文件接口和轨迹接口。

它们不经过 ``dispatch_http_request``，原本直接采信请求里的用户标识。启用用户面认证后
先过门禁，再按认证出的用户处理。
"""

from __future__ import annotations

import base64
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.web import web_http_dispatch as dispatch_mod
from agent_gateway.channel_manager.web.enterprise_files import (
    register_enterprise_file_routes,
)
from agent_gateway.channel_manager.web.trajectory_http import attach_trajectory_routes
from agent_gateway.common.obs_files import AttachmentStore, object_prefix
from agent_gateway.enterprise.user_plane_auth import user_plane_gate as gate_mod
from agent_gateway.enterprise.user_plane_auth.user_plane_gate import (
    UserPlaneUnavailable,
    UserPlaneVerdict,
)
from tests.unit_tests.channel.test_trajectory_http import _metadata_loader
from tests.unit_tests.gateway.test_web_http_user_plane import _DENIED, _FakeGate


@pytest.fixture
def gate(monkeypatch: pytest.MonkeyPatch) -> _FakeGate:
    fake = _FakeGate()
    monkeypatch.setattr(dispatch_mod, "user_plane_enabled", lambda: True)
    monkeypatch.setattr(gate_mod, "get_user_plane_gate", lambda: fake)
    return fake


async def _request(app: FastAPI, method: str, path: str, **kwargs) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
        return await client.request(method, path, **kwargs)


_MISMATCH = UserPlaneVerdict(allowed=False, status=403, code="USER_MISMATCH", message="user mismatch")
_UPLOAD = {"filename": "a.txt", "content_base64": base64.b64encode(b"hello").decode()}


def _file_app(monkeypatch: pytest.MonkeyPatch) -> tuple[FastAPI, list[tuple]]:
    app = FastAPI()
    captured: list[tuple] = []

    def upload(*args):
        captured.append(args)
        return {"url": "http://obs/signed", "name": args[1], "size": len(args[0])}

    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload, remove_upload=remove))
    register_enterprise_file_routes(app, SimpleNamespace())
    return app, captured


def remove(*_args) -> None:
    return None


class TestEnterpriseFiles:
    @pytest.mark.asyncio
    async def test_the_upload_is_stored_under_the_authenticated_user(self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch) -> None:
        app, captured = _file_app(monkeypatch)

        response = await _request(app, "POST", "/file-api/upload-obs", headers={"Authorization": "Bearer t"}, json=_UPLOAD)

        assert response.json()["ok"] is True
        # 请求里没有用户标识，对象前缀里的用户来自平台会话。
        assert captured[0][2] == object_prefix("org-a", "bot-1", "u-alice")

    @pytest.mark.asyncio
    async def test_a_declared_user_other_than_the_session_user_is_refused(self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch) -> None:
        app, captured = _file_app(monkeypatch)
        gate.verdict = _MISMATCH

        response = await _request(app, "POST", "/file-api/upload-obs", headers={"Authorization": "Bearer t", "X-User-Id": "u-bob"}, json=_UPLOAD)

        assert response.status_code == 403
        assert response.json()["code"] == "USER_MISMATCH"
        assert captured == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method, path",
        [
            ("GET", "/file-api/raw-file"),
            ("POST", "/file-api/upload-obs"),
            ("DELETE", "/file-api/upload-obs"),
            ("GET", "/file-api/download?url=http://obs/bucket/uploads/x/a"),
        ],
    )
    async def test_every_file_route_refuses_a_denied_request(self, gate: _FakeGate, method: str, path: str) -> None:
        gate.verdict = _DENIED
        app = FastAPI()
        register_enterprise_file_routes(app, SimpleNamespace())

        response = await _request(app, method, path, headers={"Authorization": "Bearer t"})

        assert response.status_code == 403
        assert response.json()["code"] == "INSTANCE_NOT_ADMITTED"

    @pytest.mark.asyncio
    async def test_a_small_json_body_is_handed_to_the_gate_for_reconciliation(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app, _captured = _file_app(monkeypatch)
        upload = {**_UPLOAD, "user_id": "u-bob"}

        response = await _request(app, "POST", "/file-api/upload-obs", headers={"Authorization": "Bearer t"}, json=upload)

        assert response.json()["ok"] is True
        # 正文里的身份字段与请求头、query 一样交给门禁对账。
        assert gate.facts[-1].body == upload

        removed = await _request(
            app, "DELETE", "/file-api/upload-obs",
            headers={"Authorization": "Bearer t"}, json={"url": "http://obs/signed"},
        )

        # 门禁读过正文之后，处理函数仍然读得到它。
        assert removed.json()["ok"] is True

    @pytest.mark.asyncio
    async def test_a_large_body_is_left_to_the_handler(
        self, gate: _FakeGate, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        app, captured = _file_app(monkeypatch)
        upload = {**_UPLOAD, "content_base64": base64.b64encode(b"x" * (100 * 1024)).decode()}

        response = await _request(app, "POST", "/file-api/upload-obs", headers={"Authorization": "Bearer t"}, json=upload)

        assert response.json()["ok"] is True
        # 超过上限的正文由处理函数按大小限制读取，门禁不先把它读进内存。
        assert gate.facts[-1].body is None
        assert len(captured) == 1

    @pytest.mark.asyncio
    async def test_the_declared_identity_is_still_used_when_the_user_plane_is_disabled(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(dispatch_mod, "user_plane_enabled", lambda: False)
        app, captured = _file_app(monkeypatch)

        response = await _request(
            app,
            "POST",
            "/file-api/upload-obs",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
            json=_UPLOAD,
        )

        assert response.json()["ok"] is True
        assert captured[0][2] == object_prefix("g", "b", "u")


def _trajectory_app(calls: list) -> FastAPI:
    async def fetch(method, params, user_id=None):
        calls.append(user_id)
        return True, {"result": {"items": []}}

    app = FastAPI()
    attach_trajectory_routes(app, SimpleNamespace(), metadata_loader=_metadata_loader(), fetch=fetch)
    return app


class TestTrajectory:
    @pytest.mark.asyncio
    async def test_the_read_is_routed_by_the_authenticated_user(self, gate: _FakeGate) -> None:
        calls: list = []
        app = _trajectory_app(calls)

        response = await _request(
            app, "GET", "/api/trajectory/sessions/session-1/subjects", headers={"Authorization": "Bearer t"}
        )

        assert response.status_code == 200
        # 请求里没有用户标识；读取按认证出的用户进行。
        assert calls == ["u-alice"]

    @pytest.mark.asyncio
    async def test_a_declared_user_other_than_the_session_user_is_refused(self, gate: _FakeGate) -> None:
        gate.verdict = _MISMATCH
        calls: list = []
        app = _trajectory_app(calls)

        response = await _request(
            app,
            "GET",
            "/api/trajectory/sessions/session-1/subjects",
            headers={"Authorization": "Bearer t", "X-User-Id": "u-bob"},
        )

        assert response.status_code == 403
        assert response.json() == {"error": "user mismatch", "code": "USER_MISMATCH"}
        assert calls == []

    @pytest.mark.asyncio
    async def test_unavailable_dependencies_answer_503(self, gate: _FakeGate) -> None:
        gate.error = UserPlaneUnavailable("ConnectTimeout")
        calls: list = []
        app = _trajectory_app(calls)

        response = await _request(
            app, "GET", "/api/trajectory/sessions/session-1/subjects", headers={"Authorization": "Bearer t"}
        )

        assert response.status_code == 503
        assert response.json()["code"] == "SERVICE_UNAVAILABLE"

    @pytest.mark.asyncio
    async def test_paths_outside_the_trajectory_prefix_are_not_gated(self, gate: _FakeGate) -> None:
        calls: list = []
        app = _trajectory_app(calls)

        response = await _request(app, "GET", "/api/v1/health")

        assert response.status_code == 404
        assert gate.facts == []
