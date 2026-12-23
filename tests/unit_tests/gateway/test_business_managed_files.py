# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from dataclasses import asdict, replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.extensions_v2 import assembly, business_runtime
from agent_gateway.extensions_v2.business_models import FileEntries, FileRead, FileWritten, Rejected, TargetSpec
from agent_gateway.routing.container_files import AgentFileDownloadChunk, AgentOSFileTransferError
from agent_gateway.southbound.orchestration.managed.router import ManagedRouter, AgentFileError


def setup_client():
    client = object.__new__(ManagedRouter)
    held = SimpleNamespace(key="key", info=SimpleNamespace(agent_id="agent"))
    client._resolve_file_runtime = AsyncMock(return_value=("instance", held))
    client._agent_manager = SimpleNamespace(release=AsyncMock())
    chunk = AgentFileDownloadChunk(b"abc", "/home/agentos/a.txt", 2, 3, 5, "text/plain", True)
    client._backend = SimpleNamespace(
        upload_agent_file=AsyncMock(return_value={"path": "/home/agentos/a.txt", "size": 3}),
        download_agent_file=AsyncMock(return_value=chunk),
        list_agent_files=AsyncMock(return_value=[{"path": "a.txt"}]),
    )
    return client, chunk


async def entry(client, operation, **changes):
    kwargs = dict(user_id="user", session_id="session", agent_type="jiuwenswarm",
                  instance_id="private-instance", auth_headers={"Authorization": "secret"})
    if operation == "upload":
        kwargs.update(path="a.txt", content=b"abc")
    elif operation == "download":
        kwargs.update(path="/home/agentos/a.txt")
    else:
        kwargs.update(dir_path="/home/agentos")
    kwargs.update(changes)
    return await getattr(client, f"{operation}_container_file" if operation != "list" else "list_container_files")(**kwargs)


@pytest.mark.parametrize("operation", ["upload", "download", "list"])
async def test_disabled_native_preserves_contract_and_hold(monkeypatch, operation):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client, chunk = setup_client()
    result = await entry(client, operation)
    expected = {"upload": {"path": "/home/agentos/a.txt", "size": 3},
                "download": chunk, "list": [{"path": "a.txt"}]}[operation]
    assert result == expected
    client._resolve_file_runtime.assert_awaited_once_with(
        user_id="user", agent_type="jiuwenswarm", session_id="session",
        instance_id="private-instance", acquire=True,
    )
    client._agent_manager.release.assert_awaited_once_with("key", expected_agent_id="agent")


@pytest.mark.parametrize("operation", ["upload", "download", "list"])
@pytest.mark.parametrize("reject", [False, True])
async def test_takeover_has_no_native_side_effect(monkeypatch, operation, reject):
    client, chunk = setup_client()
    metadata = asdict(chunk)
    metadata.pop("data")
    replacements = {"upload": FileWritten("custom", {"size": 7}),
                    "download": FileRead(b"abc", metadata), "list": FileEntries(({"path": "custom"},))}

    async def invoke(name, value, native):
        assert name == "gateway.southbound_file"
        assert value.context.principal_id == "user"
        assert value.context.session_id == "session"
        assert value.target is None
        assert "secret" not in repr(value)
        assert "client" not in value.options and "runtime" not in value.options
        return Rejected("FORBIDDEN", "blocked") if reject else replacements[operation]

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    if reject:
        with pytest.raises(AgentOSFileTransferError) as exc:
            await entry(client, operation)
        assert exc.value.code == "FORBIDDEN"
    else:
        result = await entry(client, operation)
        assert result == {"upload": {"path": "custom", "size": 7}, "download": chunk,
                          "list": [{"path": "custom"}]}[operation]
    client._resolve_file_runtime.assert_not_awaited()
    client._agent_manager.release.assert_not_awaited()
    for method in vars(client._backend).values():
        method.assert_not_awaited()


@pytest.mark.parametrize("operation", ["upload", "download", "list"])
async def test_current_path_content_and_options_consumed(monkeypatch, operation):
    client, _ = setup_client()

    async def invoke(name, value, native):
        if operation == "upload":
            current = replace(value, path="new.txt", content=b"new", options={"dir_prefix": "docs"})
        elif operation == "download":
            current = replace(value, path="/home/agentos/new.txt", options={"offset": 4, "limit": 8})
        else:
            current = replace(value, path="/home/agentos/new", options={"recursive": True, "max_depth": 2})
        return await native(current)

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    await entry(client, operation)
    method = getattr(client._backend, {"upload": "upload_agent_file", "download": "download_agent_file",
                                      "list": "list_agent_files"}[operation])
    method.assert_awaited_once()
    assert method.call_args.args[:2] == ("instance", {"upload": "/home/agentos/docs/new.txt",
                                                    "download": "/home/agentos/new.txt",
                                                    "list": "/home/agentos/new"}[operation])
    if operation == "upload":
        assert method.call_args.args[2] == b"new"
    elif operation == "download":
        assert method.call_args.kwargs["offset"] == 4
        assert method.call_args.kwargs["limit"] == 8
    else:
        assert method.call_args.kwargs["recursive"] is True
        assert method.call_args.kwargs["max_depth"] == 2


@pytest.mark.parametrize("operation", ["upload", "download", "list"])
@pytest.mark.parametrize("change", ["target", "operation", "path"])
async def test_invalid_current_intent_never_resolves(monkeypatch, operation, change):
    client, _ = setup_client()

    async def invoke(name, value, native):
        changes = {"target": {"target": TargetSpec(service_url="https://untrusted")},
                   "operation": {"operation": "delete"}, "path": {"path": "../secret"}}
        return await native(replace(value, **changes[change]))

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    with pytest.raises(AgentOSFileTransferError) as exc:
        await entry(client, operation)
    assert exc.value.code == ("BAD_REQUEST" if change == "path" else "NOT_SUPPORTED")
    client._resolve_file_runtime.assert_not_awaited()


@pytest.mark.parametrize("operation", ["upload", "download", "list"])
async def test_backend_failure_releases_hold(monkeypatch, operation):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client, _ = setup_client()
    method = getattr(client._backend, {"upload": "upload_agent_file", "download": "download_agent_file",
                                      "list": "list_agent_files"}[operation])
    method.side_effect = AgentFileError("missing", error_code="NOT_FOUND")
    with pytest.raises(AgentOSFileTransferError) as exc:
        await entry(client, operation)
    assert exc.value.code == "NOT_FOUND"
    client._agent_manager.release.assert_awaited_once()


async def test_negative_depth_has_no_resolve(monkeypatch):
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: None)
    client, _ = setup_client()
    with pytest.raises(AgentOSFileTransferError, match="max_depth"):
        await entry(client, "list", max_depth=-1)
    client._resolve_file_runtime.assert_not_awaited()


@pytest.mark.parametrize("operation", ["upload", "download", "list"])
@pytest.mark.parametrize("takeover", [False, True])
async def test_real_bus_next_and_takeover(monkeypatch, operation, takeover):
    from openjiuwen.core.events import OPS_BUILD_EVENT_TYPE, Event, ExtensionEventBus
    from agent_gateway.extensions_v2.handler_ops.gateway_ops import build_gateway_ops_build_handler

    client, chunk = setup_client()
    bus = ExtensionEventBus()
    business_runtime.register_business_events(bus)
    bus.register_event_handler(OPS_BUILD_EVENT_TYPE, build_gateway_ops_build_handler(bus), {})
    await bus.trigger(Event(OPS_BUILD_EVENT_TYPE, None))
    runtime = SimpleNamespace(bus=bus, config=SimpleNamespace(enabled=True), _started=True)
    monkeypatch.setattr(assembly, "get_gateway_runtime", lambda: runtime)

    async def handler(event, ops, next_handler):
        if takeover:
            return Rejected("FORBIDDEN", "blocked")
        return await next_handler(event)

    bus.register_event_handler("gateway.southbound_file", handler, {})
    if takeover:
        with pytest.raises(AgentOSFileTransferError, match="blocked"):
            await entry(client, operation)
        client._resolve_file_runtime.assert_not_awaited()
    else:
        await entry(client, operation)
        client._resolve_file_runtime.assert_awaited_once()
        client._agent_manager.release.assert_awaited_once()


async def test_upload_authoritative_path_wins_over_metadata(monkeypatch):
    client, _ = setup_client()

    async def invoke(name, value, native):
        return FileWritten("/home/agentos/real.txt", {"path": "/spoofed.txt", "size": 7})

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    assert await entry(client, "upload") == {"path": "/home/agentos/real.txt", "size": 7}


@pytest.mark.parametrize("operation,result", [
    ("upload", FileWritten("", {})),
    ("upload", FileWritten("/x", ["not", "mapping"])),
    ("upload", FileWritten("/x", {1: "non-string-key"})),
    ("download", FileRead(b"abc", ["not", "mapping"])),
    ("download", FileRead(b"abc", {1: "non-string-key"})),
    ("list", FileEntries("not-a-list")),
    ("list", FileEntries(({"path": "a.txt"}, "not-a-mapping"))),
    ("list", FileEntries(({1: "non-string-key"},))),
])
async def test_malformed_managed_file_results_fail_closed(monkeypatch, operation, result):
    client, _ = setup_client()

    async def invoke(name, value, native):
        return result

    monkeypatch.setattr(business_runtime, "invoke_business", invoke)
    with pytest.raises(AgentOSFileTransferError) as exc:
        await entry(client, operation)
    assert exc.value.code == "INTERNAL_ERROR"
