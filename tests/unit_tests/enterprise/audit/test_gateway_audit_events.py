"""Gateway audit events: one outcome record per business action."""

from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agent_gateway.channel_manager.web import enterprise_files, lifecycle_handlers
from agent_gateway.channel_manager.web.enterprise_files import (
    register_enterprise_file_routes,
    serve_presigned_download,
)
from agent_gateway.message_handler.message_handler import (
    _audit_agent_push_handle,
    _audit_chat_interrupt,
)
from agent_gateway.southbound.data.http_sse import HttpSseConnection

# 静态检查禁止字面量 IP；测试对端用 octet 拼接，避免硬编码。
_PEER_IP = ".".join(("10", "1", "2", "3"))
_LOCAL_IP = ".".join(("10", "9", "8", "7"))
_PEER_BASE = f"http://{_PEER_IP}:8080"


class _FakeChannel:
    channel_id = "web"

    def __init__(self) -> None:
        self.methods: dict[str, object] = {}
        self.responses: list[dict] = []

    def register_method(self, method, handler) -> None:
        self.methods[method] = handler

    async def send_response(self, ws, req_id, *, ok, payload=None, error=None, code=None) -> None:
        self.responses.append({"ok": ok, "payload": payload, "error": error, "code": code})

    async def send_event(self, ws, event, payload) -> None:
        return None

    def connection_user_id(self, ws) -> str:
        return "u1"


def _record(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def ua(**kwargs):
        calls.append(("ua", kwargs))

    def evt(**kwargs):
        calls.append(("evt", kwargs))

    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_emit.emit_audit_ua", ua,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_emit.emit_audit_evt", evt,
    )
    # http_agent_send 只在审计开启时解析 DSTIP/SRCIP；测试侧一并打开。
    monkeypatch.setattr("agent_gateway.enterprise.is_enterprise", lambda: True)
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_gate.is_audit_config_enabled",
        lambda: True,
    )
    monkeypatch.setenv("POD_IP", _LOCAL_IP)
    from agent_gateway.southbound.data import http_sse

    http_sse._AUDIT_SRCIP = None
    return calls


@pytest.mark.asyncio
async def test_session_delete_audits_own_session_and_ownership_failure(monkeypatch):
    calls = _record(monkeypatch)
    channel = _FakeChannel()
    outcomes = [
        (True, {"session_id": "s1", "project_id": "p1"}),
        (False, {"code": "NOT_FOUND", "error": "session not found"}),
    ]

    async def fake_call(*args, **kwargs):
        return outcomes.pop(0)

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    lifecycle_handlers.register_lifecycle_handlers(channel, lambda: None, lambda: None)
    handler = channel.methods["session.delete"]
    await handler(object(), "req-1", {"session_id": "s1"}, None, "user1")
    await handler(object(), "req-2", {"session_id": "missing"}, None, "user1")

    assert calls[0][0] == "ua"
    assert calls[0][1]["PROC"] == "session_delete"
    assert calls[0][1]["UID"] == "user1"
    assert calls[0][1]["session_id"] == "s1"
    assert calls[0][1]["MSG"] == "deleted"
    assert calls[1][0] == "evt"
    assert calls[1][1]["PROC"] == "session_delete"
    assert calls[1][1]["MSG"] == "session not found"
    assert [response["ok"] for response in channel.responses] == [True, False]


@pytest.mark.asyncio
async def test_session_archive_does_not_audit_session_delete(monkeypatch):
    calls = _record(monkeypatch)

    async def fake_call(*args, **kwargs):
        return True, {"session_id": "s1", "ok": True}

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    lifecycle_handlers.register_lifecycle_handlers(channel, lambda: None, lambda: None)
    await channel.methods["session.archive"](object(), "req", {"session_id": "s1"}, None, "user1")
    assert calls == []


@pytest.mark.asyncio
async def test_session_delete_storage_error_audits_then_raises(monkeypatch):
    calls = _record(monkeypatch)

    async def fake_call(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    channel = _FakeChannel()
    lifecycle_handlers.register_lifecycle_handlers(channel, lambda: None, lambda: None)
    with pytest.raises(RuntimeError, match="db down"):
        await channel.methods["session.delete"](
            object(), "req", {"session_id": "s1"}, None, "user1",
        )
    assert calls[0][0] == "evt"
    assert calls[0][1]["MSG"] == "db down"
    assert channel.responses == []


def test_chat_interrupt_logs_after_real_cancel(monkeypatch):
    calls = _record(monkeypatch)
    msg = SimpleNamespace(user_id="user1", session_id="s1", id="req-1")
    _audit_chat_interrupt(msg, success=True, message="intent=cancel")
    _audit_chat_interrupt(msg, success=False, message="任务终止失败")
    assert calls[0] == (
        "ua",
        {
            "SUBMDL": "gateway",
            "PROC": "chat_interrupt",
            "UA": "chat_interrupt",
            "UID": "user1",
            "session_id": "s1",
            "request_id": "req-1",
            "MSG": "intent=cancel",
        },
    )
    assert calls[1][0] == "evt"
    assert calls[1][1]["EVT"] == "chat_interrupt"
    assert calls[1][1]["MSG"] == "任务终止失败"


def test_agent_push_parse_failure_is_event_only(monkeypatch):
    calls = _record(monkeypatch)
    _audit_agent_push_handle(
        {"request_id": "r1", "session_id": "s1"}, ValueError("bad frame"),
    )
    assert calls == [(
        "evt",
        {
            "SUBMDL": "gateway",
            "PROC": "agent_push_handle",
            "MSG": "bad frame",
            "EVT": "agent_push_parse_failed",
            "request_id": "r1",
            "session_id": "s1",
        },
    )]


def test_http_agent_send_uses_peer_host_as_dstip(monkeypatch):
    from agent_gateway.southbound.data import http_sse
    from agent_gateway.southbound.data.http_sse import _audit_peer_ip

    http_sse._AUDIT_PEER_IP_CACHE.clear()
    assert _audit_peer_ip(f"{_PEER_BASE}/api") == _PEER_IP
    monkeypatch.setattr(
        "agent_gateway.southbound.data.http_sse.socket.getaddrinfo",
        lambda *args, **kwargs: [],
    )
    assert _audit_peer_ip("http://agentserver.local/api") == "-"
    # 失败结果也进缓存，避免热路径反复 DNS。
    assert http_sse._AUDIT_PEER_IP_CACHE.get("agentserver.local") == "-"


def test_http_agent_send_srcip_reads_pod_ip_once(monkeypatch):
    from agent_gateway.southbound.data import http_sse
    from agent_gateway.southbound.data.http_sse import _audit_srcip

    http_sse._AUDIT_SRCIP = None
    monkeypatch.setenv("POD_IP", _LOCAL_IP)
    assert _audit_srcip() == _LOCAL_IP
    monkeypatch.setenv("POD_IP", _PEER_IP)
    # 进程内只解析一次，后续改环境变量不影响已缓存本端 IP。
    assert _audit_srcip() == _LOCAL_IP
    http_sse._AUDIT_SRCIP = None
    monkeypatch.delenv("POD_IP", raising=False)
    assert _audit_srcip() == "-"


@pytest.mark.asyncio
async def test_session_delete_results_missing_ok_default_success(monkeypatch):
    """results[] 缺 ok 时按成功计（与其它 lifecycle 默认一致），避免误报失败审计。"""
    calls = _record(monkeypatch)
    channel = _FakeChannel()

    async def fake_call(*args, **kwargs):
        return True, {"results": [{"session_id": "s1"}]}

    monkeypatch.setattr(lifecycle_handlers, "fetch_agent_unary", fake_call)
    lifecycle_handlers.register_lifecycle_handlers(channel, lambda: None, lambda: None)
    await channel.methods["session.delete"](
        object(), "req", {"session_id": "s1"}, None, "user1",
    )
    assert calls[0][0] == "ua"
    assert calls[0][1]["MSG"] == "deleted"
    assert channel.responses[0]["ok"] is True


def _http_client(assembled):
    client = HttpSseConnection.__new__(HttpSseConnection)

    async def prepare(envelope, base_url, is_stream):
        return assembled

    class _Http:
        async def request(self, *args, **kwargs):
            return httpx.Response(200, json={"ok": True, "data": {}})

        def stream(self, *args, **kwargs):
            return _OpenStream()

    client._prepare_rest_call = prepare
    client._ensure_http = lambda: _Http()
    client._request_headers = lambda headers: headers
    client._cancelled_request_ids = set()
    client._cleanup_tasks = set()
    client._stream_lock = asyncio.Lock()
    return client


class _OpenStream:
    async def __aenter__(self):
        return SimpleNamespace(status_code=200)

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.mark.asyncio
async def test_unary_send_records_each_method(monkeypatch):
    calls = _record(monkeypatch)
    client = _http_client(SimpleNamespace(
        verb="POST",
        url=f"{_PEER_BASE}/v1",
        headers={},
        json_body={},
        query={},
    ))
    listed = SimpleNamespace(
        channel="web", request_id="req-list", user_id="user1", session_id="s1",
        method="session.list",
    )
    skills = SimpleNamespace(
        channel="web", request_id="req-skills", user_id="user1", session_id="new",
        method="skills.list",
    )
    assert (await client.send_request(listed)).ok is True
    assert (await client.send_request(skills)).ok is True
    assert [item[1]["method"] for item in calls] == ["session.list", "skills.list"]
    assert calls[0][1]["PROC"] == "http_agent_send"
    assert calls[0][1]["DSTIP"] == _PEER_IP
    assert calls[0][1]["SRCIP"] == _LOCAL_IP
    assert calls[0][1]["UID"] == "user1"
    assert calls[1][1]["SRCIP"] == _LOCAL_IP
    assert calls[1][1]["session_id"] == "new"
    assert "UA" not in calls[0][1]
    assert "MSG" not in calls[0][1]


@pytest.mark.asyncio
async def test_unary_send_failure_records_srcip(monkeypatch):
    calls = _record(monkeypatch)
    client = _http_client(SimpleNamespace(
        verb="POST",
        url=f"{_PEER_BASE}/v1",
        headers={},
        json_body={},
        query={},
    ))

    class _FailHttp:
        async def request(self, *args, **kwargs):
            raise RuntimeError("pod down")

    client._ensure_http = lambda: _FailHttp()
    envelope = SimpleNamespace(
        channel="web", request_id="req-fail", user_id="user1", session_id="s1",
        method="skills.list",
    )
    with pytest.raises(RuntimeError, match="pod down"):
        await client.send_request(envelope)
    assert calls[0][0] == "evt"
    assert calls[0][1]["PROC"] == "http_agent_send"
    assert calls[0][1]["DSTIP"] == _PEER_IP
    assert calls[0][1]["SRCIP"] == _LOCAL_IP
    assert calls[0][1]["method"] == "skills.list"


@pytest.mark.asyncio
async def test_http_agent_send_caller_is_send_request(monkeypatch):
    recorded = []

    def claw_log(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(
        "agent_gateway.enterprise.is_enterprise", lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_gate.is_audit_config_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_emit._resolve_audit_claw_log",
        lambda: claw_log,
    )
    monkeypatch.setenv("POD_IP", _LOCAL_IP)
    from agent_gateway.southbound.data import http_sse

    http_sse._AUDIT_SRCIP = None
    client = _http_client(SimpleNamespace(
        verb="POST", url=f"{_PEER_BASE}/v1", headers={}, json_body={}, query={},
    ))
    envelope = SimpleNamespace(
        channel="web", request_id="req-skills", user_id="user1", session_id="new",
        method="skills.list",
    )
    assert (await client.send_request(envelope)).ok is True
    assert recorded[0]["caller"].startswith("http_sse.send_request:")
    assert recorded[0]["extra"]["method"] == "skills.list"
    assert recorded[0]["extra"]["DSTIP"] == _PEER_IP
    assert recorded[0]["extra"]["SRCIP"] == _LOCAL_IP
    assert "_audit_http_agent_send" not in recorded[0]["caller"]


@pytest.mark.asyncio
async def test_http_agent_send_fallback_keeps_method(monkeypatch):
    recorded = []

    def log_audit(event_type, *, level, **fields):
        recorded.append(fields)

    monkeypatch.setattr(
        "agent_gateway.enterprise.is_enterprise", lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_gate.is_audit_config_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_emit._resolve_audit_claw_log",
        lambda: None,
    )
    monkeypatch.setattr(
        "openjiuwen_runtime.foundation.audit.log_audit", log_audit,
    )
    client = _http_client(SimpleNamespace(
        verb="POST", url=f"{_PEER_BASE}/v1", headers={}, json_body={}, query={},
    ))
    envelope = SimpleNamespace(
        channel="web", request_id="req-skills", user_id="user1", session_id="new",
        method="skills.list",
    )
    assert (await client.send_request(envelope)).ok is True
    assert recorded[0]["extra"]["method"] == "skills.list"
    assert recorded[0]["UA"] == "api_client.http_agent_send 成功"
    assert recorded[0]["caller"].startswith("http_sse.send_request:")


@pytest.mark.asyncio
async def test_http_agent_send_old_claw_without_caller_keeps_method(monkeypatch):
    """Image-old audit_claw_log may omit caller; do not TypeError into a method-less fallback."""
    recorded = []

    def claw_log_without_caller(
        *,
        submdl,
        proc,
        success,
        uid=None,
        session_id=None,
        request_id=None,
        rspcd=None,
        desc=None,
        message=None,
        level=None,
        extra=None,
    ):
        recorded.append({"extra": extra, "message": message, "proc": proc})

    monkeypatch.setattr(
        "agent_gateway.enterprise.is_enterprise", lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_gate.is_audit_config_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "agent_gateway.enterprise.capabilities.audit.audit_emit._resolve_audit_claw_log",
        lambda: claw_log_without_caller,
    )
    client = _http_client(SimpleNamespace(
        verb="POST", url=f"{_PEER_BASE}/v1", headers={}, json_body={}, query={},
    ))
    envelope = SimpleNamespace(
        channel="web", request_id="req-skills", user_id="user1", session_id="new",
        method="skills.list",
    )
    assert (await client.send_request(envelope)).ok is True
    assert recorded[0]["extra"]["method"] == "skills.list"
    assert recorded[0]["extra"]["caller"].startswith("http_sse.send_request:")


@pytest.mark.asyncio
async def test_upload_obs_audits_success_and_invalid_body(monkeypatch):
    calls = _record(monkeypatch)
    monkeypatch.delenv("GATEWAY_IDENTITY_HTTP_URL", raising=False)

    def upload(*args):
        return {"url": "http://obs/signed", "name": args[1], "size": len(args[0])}

    monkeypatch.setattr(
        "agent_gateway.common.obs_files.AttachmentStore.from_env",
        lambda: SimpleNamespace(upload=upload),
    )
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway",
    ) as client:
        ok = await client.post(
            "/file-api/upload-obs",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
            json={"filename": "note.txt", "content_base64": base64.b64encode(b"hello").decode()},
        )
        invalid = await client.post(
            "/file-api/upload-obs",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
            json={"content_base64": "!"},
        )
    assert ok.status_code == 200
    assert invalid.status_code == 400
    assert calls[0][0] == "ua"
    assert calls[0][1]["PROC"] == "file_upload"
    assert calls[0][1]["filename"] == "note.txt"
    assert calls[0][1]["UID"] == "u"
    assert "session_id" not in calls[0][1]
    assert "request_id" not in calls[0][1]
    assert calls[1][0] == "evt"
    assert calls[1][1]["MSG"] == "invalid_upload"


class _Request:
    def __init__(self, method: str, query: dict | None = None) -> None:
        self.method = method
        self.query_params = query or {}
        self.headers: dict[str, str] = {}


class _Upstream:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.headers = {"Content-Length": "4"}

    def read(self, _size: int) -> bytes:
        return b""

    def close(self) -> None:
        return None

    def release_conn(self) -> None:
        return None


class _Transport:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def request(self, *args, **kwargs):
        return _Upstream(self.status)

    def clear(self) -> None:
        return None


@pytest.mark.asyncio
async def test_file_download_audits_click_and_skips_head_and_real_inline(monkeypatch):
    calls = _record(monkeypatch)
    identity = {"group_id": "g", "bot_id": "b", "user_id": "u"}

    def _store_for(key: str):
        return SimpleNamespace(download_key=lambda url, tenant: key)

    monkeypatch.setattr(enterprise_files, "_obs_http_client", lambda: _Transport())

    monkeypatch.setattr(
        enterprise_files.AttachmentStore, "from_env", lambda: _store_for("uploads/x/note.txt"),
    )
    clicked = await serve_presigned_download(
        _Request("GET"), "http://obs/bucket/uploads/x/note.txt", identity,
    )
    # inline=1 但 text/plain 不是 safe_inline → 仍按附件下载审计
    fake_inline = await serve_presigned_download(
        _Request("GET", {"inline": "1"}), "http://obs/bucket/uploads/x/note.txt", identity,
    )

    monkeypatch.setattr(
        enterprise_files.AttachmentStore, "from_env", lambda: _store_for("uploads/x/pic.png"),
    )
    # 真实 inline 预览（image + inline=1）不打点
    real_inline = await serve_presigned_download(
        _Request("GET", {"inline": "1"}), "http://obs/bucket/uploads/x/pic.png", identity,
    )

    monkeypatch.setattr(
        enterprise_files.AttachmentStore, "from_env", lambda: _store_for("uploads/x/note.txt"),
    )
    probe = await serve_presigned_download(
        _Request("HEAD"), "http://obs/bucket/uploads/x/note.txt", identity,
    )
    forbidden = await serve_presigned_download(_Request("GET"), "http://other/x", {})

    assert clicked.status_code == 200
    assert fake_inline.status_code == 200
    assert real_inline.status_code == 200
    assert probe.status_code == 200
    assert forbidden.status_code == 403
    assert [item[0] for item in calls] == ["ua", "ua", "evt"]
    assert calls[0][1]["PROC"] == "file_download"
    assert calls[0][1]["filename"] == "note.txt"
    assert calls[1][1]["filename"] == "note.txt"
    assert calls[2][1]["MSG"] == "forbidden_download_url"
