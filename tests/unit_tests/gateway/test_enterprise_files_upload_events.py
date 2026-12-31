import base64
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi import FastAPI

from agent_gateway.common.obs_files import AttachmentStore, object_prefix
from agent_gateway.channel_manager.web.enterprise_files import (
    register_enterprise_file_routes,
)


async def _file_runtime(monkeypatch, handler):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.business_runtime import register_business_events, run_business_handler
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    bus = ExtensionEventBus()
    register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    calls = []

    async def wrapped(event, ops, next_handler):
        calls.append(event.event_input)
        return await run_business_handler(handler, object(), event, ops, next_handler)

    bus.register_event_handler("gateway.southbound_file", wrapped, {})
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)
    return calls


async def _file_request(payload=None):
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.post(
            "/file-api/upload-obs",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
            json=payload if payload is not None else {
                "filename": "original.txt", "content_base64": base64.b64encode(b"hello").decode(),
            },
        )


@pytest.mark.asyncio
async def test_file_upload_handler_takeover_has_no_store_effect(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileWritten

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return FileWritten("owned.txt", {"name": "owned.txt", "size": 9, "url": "owned"})

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert response.json() == {"ok": True, "name": "owned.txt", "size": 9, "url": "owned"}
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_next_rewrites_final_upload_and_cannot_change_prefix(monkeypatch):
    upload = Mock(return_value={"url": "signed", "name": "changed.txt", "size": 7})
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload))

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, path="../changed.txt", content=b"changed")
        result = await next_handler(replace(event, event_input=value))
        assert await next_handler(replace(event, event_input=value)) == result
        return result

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert response.json()["name"] == "changed.txt"
    upload.assert_called_once_with(b"changed", "changed.txt", object_prefix("g", "b", "u"))
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata", [None, ["invalid"], {"url": b"bytes"}])
async def test_file_upload_invalid_metadata_fails_closed(monkeypatch, metadata):
    from agent_gateway.extensions_v2.business_models import FileWritten

    async def handler(event, ops, next_handler):
        return FileWritten("owned.txt", metadata)

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "invalid_upload_result"}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_upload_ops_reentry_reuses_first_native_result(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileWritten
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    upload = Mock(side_effect=lambda data, name, prefix: {"name": name, "size": len(data), "url": name})
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload))
    results = []

    async def handler(event, ops, next_handler):
        results.append(await execute_operation(
            ops, "gateway.southbound_file",
            {"operation": "write", "path": "one.txt", "content": b"one"},
        ))
        results.append(await execute_operation(
            ops, "gateway.southbound_file",
            {"operation": "write", "path": "two.txt", "content": b"two"},
        ))
        return results[-1]

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert response.json()["name"] == "one.txt"
    assert upload.call_args_list == [((b"one", "one.txt", object_prefix("g", "b", "u")), {})]
    assert isinstance(results[0], FileWritten) and results[0] is results[1]
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"operation": "delete"},
    {"content": "not bytes"},
    {"path": 123},
    {"content": b""},
])
async def test_file_upload_native_revalidates_final_input(monkeypatch, changes):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, **changes)))

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 400
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("options", ["invalid", {"permissions": "public-read"}])
async def test_file_upload_options_reject_invalid_values(monkeypatch, options):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, options=options)
        return await next_handler(replace(event, event_input=value))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 400
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_upload_next_cannot_replace_verified_context(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        changed = replace(event.event_input.context, principal_id="other", tenant_id="other")
        return await next_handler(replace(event, event_input=replace(event.event_input, context=changed)))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 403
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_upload_store_failure_never_exposes_details(monkeypatch):
    factory = Mock(side_effect=RuntimeError("OBS_SECRET_KEY=must-not-leak"))
    monkeypatch.setattr(AttachmentStore, "from_env", factory)
    response = await _file_request()
    assert response.status_code == 503
    assert "must-not-leak" not in response.text
    factory.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("code,status,error", [
    ("INVALID_ARGUMENT", 400, "invalid_upload"),
    ("INTERNAL_ERROR", 502, "upload_failed"),
    ("GONE", 502, "upload_failed"),
    ("SERVICE_UNAVAILABLE", 503, "object_store_unavailable"),
    ("FORBIDDEN", 403, "forbidden_upload"),
])
async def test_file_upload_rejected_codes_do_not_mask_server_failures(monkeypatch, code, status, error):
    """Only INVALID_ARGUMENT is a client input error; internal failures stay 502."""
    from agent_gateway.extensions_v2.business_models import Rejected

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return Rejected(code, "OBS_SECRET_KEY=must-not-leak")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == status
    assert response.json() == {"ok": False, "error": error}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_upload_boundary_exception_maps_to_upload_failed(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def boom(*args, **kwargs):
        raise RuntimeError("OBS_SECRET_KEY=must-not-leak")

    monkeypatch.setattr(enterprise_files, "invoke_business", boom)
    response = await _file_request()
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "upload_failed"}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_upload_handler_crash_is_not_reported_as_invalid_upload(monkeypatch):
    """A crashing extension handler yields INTERNAL_ERROR and must map to 502."""
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        raise RuntimeError("OBS_SECRET_KEY=must-not-leak")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "upload_failed"}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_upload_body_and_final_content_limits_stay_enforced(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)
    monkeypatch.setattr(enterprise_files, "MAX_FILE_BYTES", 8)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, content=b"x" * 9)))

    calls = await _file_runtime(monkeypatch, handler)
    assert (await _file_request()).status_code == 400
    assert len(calls) == 1
    assert (await _file_request(payload={"content_base64": "x" * 9000})).status_code == 413
    assert len(calls) == 1
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_upload_committed_side_effect_survives_post_native_handler_failure(monkeypatch):
    from agent_gateway.enterprise.capabilities.audit import audit_emit
    from agent_gateway.extensions_v2.business_models import Rejected

    upload = Mock(return_value={"url": "signed", "name": "original.txt", "size": 5})
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload))
    audits = []
    monkeypatch.setattr(audit_emit, "emit_audit_ua", lambda **kwargs: audits.append(("success", kwargs)))
    monkeypatch.setattr(audit_emit, "emit_audit_evt", lambda **kwargs: audits.append(("failure", kwargs)))

    for failure in ("reject", "raise"):
        async def handler(event, ops, next_handler):
            await next_handler(event)
            if failure == "reject":
                return Rejected("INTERNAL_ERROR", "post-processing failed")
            raise RuntimeError("post-processing failed")

        await _file_runtime(monkeypatch, handler)
        response = await _file_request()
        assert response.status_code == 200
        assert response.json()["ok"] is True
    upload.assert_called()
    assert audits and audits[-1][0] == "success"


@pytest.mark.asyncio
async def test_file_upload_wrong_typed_result_fails_closed(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return FileRead(b"not a mutation")

    await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 502
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_upload_audit_uses_final_written_name(monkeypatch):
    from agent_gateway.enterprise.capabilities.audit import audit_emit

    upload = Mock(return_value={"url": "signed", "name": "changed.txt", "size": 7})
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(upload=upload))
    audits = []
    monkeypatch.setattr(audit_emit, "emit_audit_ua", lambda **kwargs: audits.append(("success", kwargs)))
    monkeypatch.setattr(audit_emit, "emit_audit_evt", lambda **kwargs: audits.append(("failure", kwargs)))

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, path="../changed.txt", content=b"changed")
        return await next_handler(replace(event, event_input=value))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request()
    assert response.status_code == 200
    assert upload.call_args.args[1] == "changed.txt"
    assert audits[-1][0] == "success"
    assert audits[-1][1]["filename"] == "changed.txt"
