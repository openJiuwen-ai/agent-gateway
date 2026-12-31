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


async def _file_request(url="http://obs/bucket/uploads/x/a"):
    app = FastAPI()
    register_enterprise_file_routes(app, SimpleNamespace())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway"
    ) as client:
        return await client.request(
            "DELETE", "/file-api/upload-obs",
            headers={"X-Group-Id": "g", "X-Bot-Id": "b", "X-User-Id": "u"},
            json={"url": url},
        )


@pytest.mark.asyncio
async def test_file_delete_handler_takeover_has_no_store_effect(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileMutation

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return FileMutation(event.event_input.path, "delete")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request("http://obs/bucket/owned")
    assert response.status_code == 200
    assert response.json()["ok"] is True
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_rejected_delete_never_removes_and_hides_message(monkeypatch):
    from agent_gateway.extensions_v2.business_models import Rejected

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return Rejected("FORBIDDEN", "OBS_SECRET_KEY=not-for-response")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request("http://obs/bucket/upload")
    assert response.status_code == 403
    assert "OBS_SECRET_KEY" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_delete_ops_reentry_reuses_first_native_result(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileMutation
    from agent_gateway.extensions_v2.business_runtime import execute_operation

    remove = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(remove_upload=remove))
    results = []

    async def handler(event, ops, next_handler):
        results.append(await execute_operation(
            ops, "gateway.southbound_file", {"operation": "delete", "path": "one"},
        ))
        results.append(await execute_operation(
            ops, "gateway.southbound_file", {"operation": "delete", "path": "two"},
        ))
        return results[-1]

    calls = await _file_runtime(monkeypatch, handler)
    assert (await _file_request("original")).status_code == 200
    assert remove.call_args_list == [(("one", object_prefix("g", "b", "u")), {})]
    assert isinstance(results[0], FileMutation) and results[0] is results[1]
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"operation": "write"},
    {"path": 123},
    {"path": ""},
    {"content": b"unexpected"},
])
async def test_file_delete_native_revalidates_final_input(monkeypatch, changes):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, **changes)))

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request("original")
    assert response.status_code == 400
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("options", ["invalid", {"permissions": "public-read"}])
async def test_file_delete_options_reject_invalid_values(monkeypatch, options):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        value = replace(event.event_input, options=options)
        return await next_handler(replace(event, event_input=value))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request("original")
    assert response.status_code == 400
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_delete_next_cannot_replace_verified_context(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        changed = replace(event.event_input.context, principal_id="other", tenant_id="other")
        return await next_handler(replace(event, event_input=replace(event.event_input, context=changed)))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request("original")
    assert response.status_code == 403
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_delete_next_cannot_cross_tenant_scope(monkeypatch):
    sdk = Mock()
    store = AttachmentStore(sdk, "bucket", "http://obs")
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: store)
    foreign = f"http://obs/bucket/{object_prefix('g', 'b', 'other')}{'a' * 32}/x.txt"

    async def handler(event, ops, next_handler):
        return await next_handler(replace(event, event_input=replace(event.event_input, path=foreign)))

    await _file_runtime(monkeypatch, handler)
    response = await _file_request("original")
    assert response.status_code == 400
    sdk.remove_object.assert_not_called()


@pytest.mark.asyncio
async def test_file_delete_wrong_typed_result_fails_closed(monkeypatch):
    from agent_gateway.extensions_v2.business_models import FileRead

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return FileRead(b"not a mutation")

    await _file_runtime(monkeypatch, handler)
    response = await _file_request("original")
    assert response.status_code == 502
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_delete_store_failure_never_exposes_details(monkeypatch):
    factory = Mock(side_effect=RuntimeError("OBS_SECRET_KEY=must-not-leak"))
    monkeypatch.setattr(AttachmentStore, "from_env", factory)
    response = await _file_request("original")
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
async def test_file_delete_rejected_codes_do_not_mask_server_failures(monkeypatch, code, status, error):
    """Only INVALID_ARGUMENT is a client input error; internal failures stay 502."""
    from agent_gateway.extensions_v2.business_models import Rejected

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return Rejected(code, "OBS_SECRET_KEY=must-not-leak")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request("http://obs/bucket/upload")
    assert response.status_code == status
    assert response.json() == {"ok": False, "error": error}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_delete_boundary_exception_maps_to_upload_failed(monkeypatch):
    from agent_gateway.channel_manager.web import enterprise_files

    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def boom(*args, **kwargs):
        raise RuntimeError("OBS_SECRET_KEY=must-not-leak")

    monkeypatch.setattr(enterprise_files, "invoke_business", boom)
    response = await _file_request("original")
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "upload_failed"}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_delete_handler_crash_is_not_reported_as_invalid_upload(monkeypatch):
    """A crashing extension handler yields INTERNAL_ERROR and must map to 502."""
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        raise RuntimeError("OBS_SECRET_KEY=must-not-leak")

    calls = await _file_runtime(monkeypatch, handler)
    response = await _file_request("http://obs/bucket/upload")
    assert response.status_code == 502
    assert response.json() == {"ok": False, "error": "upload_failed"}
    assert "must-not-leak" not in response.text
    factory.assert_not_called()
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_file_delete_body_limit_stays_enforced(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", factory)

    async def handler(event, ops, next_handler):
        return await next_handler(event)

    calls = await _file_runtime(monkeypatch, handler)
    assert (await _file_request("x" * 17000)).status_code == 400
    assert len(calls) == 0
    factory.assert_not_called()


@pytest.mark.asyncio
async def test_file_delete_committed_side_effect_survives_post_native_handler_failure(monkeypatch):
    from agent_gateway.extensions_v2.business_models import Rejected

    remove = Mock()
    monkeypatch.setattr(AttachmentStore, "from_env", lambda: SimpleNamespace(remove_upload=remove))

    for failure in ("reject", "raise"):
        async def handler(event, ops, next_handler):
            await next_handler(event)
            if failure == "reject":
                return Rejected("INTERNAL_ERROR", "post-processing failed")
            raise RuntimeError("post-processing failed")

        await _file_runtime(monkeypatch, handler)
        response = await _file_request("http://obs/bucket/uploads/x/a")
        assert response.status_code == 200
        assert response.json()["ok"] is True
    remove.assert_called()
