# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistent result delivery admission follows the channel capability catalog."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from agent_gateway.channel_manager import channel_manager as channel_manager_module, persistent_output
from agent_gateway.channel_manager.catalog import Capability
from agent_gateway.channel_manager.channel_manager import ChannelManager
from agent_gateway.message_handler.message_handler import MessageHandler


def _manager() -> ChannelManager:
    return ChannelManager(object.__new__(MessageHandler))


def _register_sender(manager, channel="feishu"):
    send = AsyncMock(return_value={"outcome": "delivered", "external_message_id": "receipt"})
    manager.register_channel(SimpleNamespace(
        channel_id=channel, app_id="app", persistent_app_id="app", on_message=Mock(),
        send_persistent_result=send,
    ))
    return send


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["feishu", "dingtalk"])
async def test_local_file_verification_precedes_delivery_and_receipt(channel, tmp_path, monkeypatch):
    from e2a.agent_models import AgentResponseChunk
    from e2a.wire_codec import encode_agent_chunk_for_wire

    handler = object.__new__(MessageHandler)
    ack = AsyncMock(return_value=SimpleNamespace(ok=True))
    handler.agent_client = SimpleNamespace(send_request=ack)
    manager = ChannelManager(handler)
    manager.set_persistent_output_file_resolver(persistent_output.resolve_output_file_async)
    send = _register_sender(manager, channel)
    key = "local/mate/sessions/session/output/report.txt"
    path = tmp_path / "jiuwenmate" / "workspaces" / key
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(persistent_output, "get_profile_data_dir", lambda: tmp_path)
    file = {"key": key, "file_ref": "sha256:" + hashlib.sha256(b"ok").hexdigest(),
            "size": 2, "share_mode": "attachment"}

    async def push(delivery_id):
        payload = {"event_type": "jiuwenmate.delivery.send", "delivery_id": delivery_id, "stage": "send",
                   "app_id": "app", "chat_id": "group", "channel": channel,
                   "idempotency_key": delivery_id, "file": file}
        wire = encode_agent_chunk_for_wire(
            AgentResponseChunk(request_id="req", channel_id=channel, payload=payload),
            response_id="req", sequence=0,
        )
        await handler._handle_agent_server_push(wire)
        await asyncio.gather(*handler._fire_and_forget_tasks)
        receipt = ack.await_args.args[0]
        assert receipt.method == "jiuwenmate.delivery.ack"
        assert receipt.channel == channel
        assert receipt.params["delivery_id"] == delivery_id
        return receipt.params

    path.write_bytes(b"ok")
    delivered = await push("original")
    assert delivered["outcome"] == "delivered" and delivered["external_message_id"] == "receipt"
    assert send.await_args.kwargs["file_path"] == str(path)
    path.write_bytes(b"no")
    failed = await push("changed")
    assert failed["outcome"] == "failed" and failed["error_code"] == "OUTPUT_FILE_MISSING"
    monkeypatch.setattr(persistent_output, "resolve_output_file", Mock(side_effect=RuntimeError("resolver")))
    unknown = await push("unexpected")
    assert unknown["outcome"] == "unknown" and unknown["error_code"] == "GATEWAY_DELIVERY_ERROR"
    assert ack.await_count == 3
    send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_pending_file_check_does_not_block_text_or_send_after_retirement(monkeypatch, tmp_path, cancel):
    manager = _manager()
    send = _register_sender(manager)
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    entered, finished = asyncio.Event(), asyncio.Event()
    release = threading.Event()

    def check(*args):
        loop.call_soon_threadsafe(entered.set)
        try:
            assert threading.get_ident() != owner
            assert release.wait(3)
            return tmp_path / "verified"
        finally:
            loop.call_soon_threadsafe(finished.set)

    monkeypatch.setattr(persistent_output, "resolve_output_file", check)
    manager.set_persistent_output_file_resolver(persistent_output.resolve_output_file_async)
    route = {"app_id": "app", "chat_id": "group", "idempotency_key": "file"}
    delivery = asyncio.create_task(manager.deliver_persistent_result({**route, "file": {"key": "local"}}))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert not delivery.done()
        text = await manager.deliver_persistent_result({**route, "text": "other", "idempotency_key": "text"})
        assert text["outcome"] == "delivered"
        assert send.await_args.kwargs["text"] == "other"
        if cancel:
            delivery.cancel()
            with pytest.raises(asyncio.CancelledError):
                await delivery
        else:
            manager.unregister_channel("feishu")
    finally:
        release.set()
        await asyncio.gather(delivery, return_exceptions=True)
    await asyncio.wait_for(finished.wait(), 2)
    if not cancel:
        assert delivery.result() == {"outcome": "pending", "error_code": "FEISHU_APP_NOT_CONNECTED"}
    send.assert_awaited_once()


@pytest.mark.asyncio
async def test_sync_file_resolver_keeps_loop_context_and_skips_uploaded_files(tmp_path):
    manager = _manager()
    send = _register_sender(manager)
    loop = asyncio.get_running_loop()

    def check(key, file_ref, size):
        assert asyncio.get_running_loop() is loop
        return tmp_path / key

    resolver = Mock(side_effect=check)
    manager.set_persistent_output_file_resolver(resolver)
    route = {"app_id": "app", "chat_id": "group", "idempotency_key": "local"}
    await manager.deliver_persistent_result({**route, "file": {"key": "report", "file_ref": "ref", "size": 2}})
    assert send.await_args.kwargs["file_path"] == str(tmp_path / "report")
    await manager.deliver_persistent_result({**route, "idempotency_key": "remote", "file": {"file_key": "uploaded"}})
    assert send.await_args.kwargs["file_key"] == "uploaded"
    resolver.assert_called_once_with("report", "ref", 2)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "channel_id",
    ["telegram", "xiaoyi", "wechat", None, "feishu_enterprise"],
)
async def test_non_persistent_channel_is_rejected(channel_id):
    result = await _manager().deliver_persistent_result({"channel": channel_id})

    assert result == {"outcome": "failed", "error_code": "INVALID_DELIVERY_CHANNEL"}


@pytest.mark.asyncio
@pytest.mark.parametrize("channel_id", ["feishu", "dingtalk", "welink"])
async def test_persistent_family_passes_capability_admission(channel_id):
    result = await _manager().deliver_persistent_result(
        {
            "channel": channel_id,
            "app_id": "cli_missing",
            "chat_id": "oc_group",
            "idempotency_key": "stable-key",
            "text": "final answer",
        }
    )

    # Admission is driven by Capability.PERSISTENT_DELIVERY, not a hardcoded
    # channel set; a capable family reaches the app-routing stage.
    assert result["error_code"] != "INVALID_DELIVERY_CHANNEL"


def test_persistent_delivery_channels_follow_catalog_capability(monkeypatch):
    descriptors = [
        SimpleNamespace(
            family="feishu",
            capabilities={Capability.PERSISTENT_DELIVERY},
        ),
        SimpleNamespace(
            family="feishu_enterprise",
            capabilities={Capability.PERSISTENT_DELIVERY},
        ),
        SimpleNamespace(
            family="custom",
            capabilities={Capability.PERSISTENT_DELIVERY},
        ),
        SimpleNamespace(family="other", capabilities=set()),
    ]
    monkeypatch.setattr(
        channel_manager_module,
        "iter_descriptors",
        lambda: iter(descriptors),
    )

    assert channel_manager_module._persistent_delivery_channels() == frozenset(
        {"feishu", "custom"}
    )
