"""DingTalk JM transport contracts; no server, model, credentials or real network."""

import asyncio
import json
import os
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.dingtalk import dingtalk_connect, dingtalk_file_service
from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
    DingTalkChannel,
    DingTalkConfig,
    DingTalkHandler,
    DingTalkMediaMessageRequest,
)
from agent_gateway.channel_manager.persistent_events import DingTalkInboundEvent
from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_file_service import DingTalkFileService


def _callback(**changes):
    return {
        "conversationType": "1", "conversationId": "conversation-test", "msgtype": "text",
        "msgId": "message-test", "senderStaffId": "staff-test", "senderId": "opaque-test",
        "senderNick": "Test sender", "robotCode": "robot-test", "text": {"content": "test task"},
        "sessionWebhook": "https://example.invalid/temporary", **changes,
    }


def _channel():
    channel = DingTalkChannel(DingTalkConfig(
        client_id="app-test", client_secret="fake-secret", robot_code="robot-test", agent_id="agent-dingtalk",
        is_default=False, api_base="https://api.example.invalid", allow_from=["staff-test"],
    ), MagicMock(spec=RobotMessageRouter))
    channel._http = AsyncMock(spec=httpx.AsyncClient)
    channel._access_token = "fake-token"
    channel._token_expiry = time.time() + 3600
    return channel


async def _send(channel, *, chat_id="staff-test", **changes):
    return await channel.send_persistent_result(
        chat_id=chat_id, text="test result", source_message_id="message-test", idempotency_key="delivery-test",
        **changes,
    )


def test_event_preserves_business_identity_and_excludes_temporary_webhook():
    event = DingTalkInboundEvent.from_callback(_callback(), app_id="trusted-app", agent_id="agent-dingtalk")
    payload = event.to_payload()
    assert payload["receiving_app_id"] == "trusted-app"
    assert payload["message_id"] == "message-test"
    assert payload["sender_staff_id"] == "staff-test"
    assert "sessionWebhook" not in payload and "senderId" not in payload
    assert DingTalkInboundEvent.from_payload(payload) == event


def test_event_accepts_a_mentioned_group_message_and_preserves_group_identity():
    callback = _callback(
        conversationType="2", isInAtList=True, chatbotUserId="bot-test",
        atUsers=[{"dingtalkId": "bot-test"}], conversationTitle="Test group",
    )
    event = DingTalkInboundEvent.from_callback(callback, app_id="trusted-app", agent_id="agent-dingtalk")

    assert event.conversation_type == "2"
    assert event.receiver_bot_mentioned is True
    assert event.conversation_id == "conversation-test"
    assert event.mention_ids == ("bot-test",)
    payload = event.to_payload()
    assert payload["conversation_type"] == "2" and payload["receiver_bot_mentioned"] is True
    assert "sessionWebhook" not in payload and "chatbotUserId" not in payload
    assert DingTalkInboundEvent.from_payload(payload) == event


def test_group_bot_stream_callback_is_authoritative_when_at_metadata_is_inconsistent():
    callback = _callback(
        conversationType="2", isInAtList=False, chatbotUserId="bot-test",
        atUsers=[{"dingtalkId": "another-user"}],
    )

    event = DingTalkInboundEvent.from_callback(callback, app_id="trusted-app", agent_id="agent-dingtalk")

    assert event.receiver_bot_mentioned is True


def test_group_broadcast_is_not_treated_as_an_explicit_bot_mention():
    callback = _callback(
        conversationType="2", isInAtList=True, chatbotUserId="bot-test",
        atUsers=[{"dingtalkId": "all"}],
    )

    event = DingTalkInboundEvent.from_callback(callback, app_id="trusted-app", agent_id="agent-dingtalk")

    assert event.mention_ids == ("all",)
    assert event.receiver_bot_mentioned is False


@pytest.mark.parametrize("changes", [
    {"senderStaffId": None}, {"conversationId": ""}, {"msgId": None},
    {"conversationType": None}, {"conversationType": "3"}, {"msgtype": "file"}, {"text": {}},
])
def test_event_never_guesses_missing_identity_or_unsupported_input(changes):
    with pytest.raises(ValueError):
        DingTalkInboundEvent.from_callback(_callback(**changes), app_id="app-test", agent_id="agent-dingtalk")


@pytest.mark.parametrize("conversation_type, endpoint, recipient", [
    ("1", "oToMessages/batchSend", {"userIds": ["staff-test"]}),
    ("2", "groupMessages/send", {"openConversationId": "conversation-test"}),
])
@pytest.mark.asyncio
async def test_channel_replies_and_media_use_the_same_recipient(conversation_type, endpoint, recipient):
    channel = _channel()
    channel._http.post.return_value = httpx.Response(200)
    await channel.send_attachment_error_reply("staff-test", "conversation-test", conversation_type)
    image_param = json.dumps({"photoURL": "media-test"})
    await channel._send_media_message(DingTalkMediaMessageRequest(
        token="fake-token", chat_id="staff-test", open_conversation_id="conversation-test",
        conversation_type=conversation_type, msg_key="sampleImageMsg", msg_param=image_param,
    ))

    text_call, media_call = channel._http.post.await_args_list
    for call in (text_call, media_call):
        assert call.args == (f"https://api.example.invalid/v1.0/robot/{endpoint}",)
        data = call.kwargs["json"]
        assert {k: data[k] for k in ("openConversationId", "userIds") if k in data} == recipient
        assert data["robotCode"] == "app-test"
    assert text_call.kwargs["json"]["msgKey"] == "sampleMarkdown"
    assert media_call.kwargs["json"]["msgKey"] == "sampleImageMsg"
    assert media_call.kwargs["json"]["msgParam"] == image_param


@pytest.mark.asyncio
async def test_persistent_group_result_uses_the_group_send_api():
    channel = _channel()
    channel._http.post = AsyncMock(return_value=httpx.Response(200, json={"processQueryKey": "group-handle"}))

    result = await _send(channel, chat_id="conversation-test", is_direct_message=False)

    assert result == {"outcome": "delivered", "external_message_id": "group-handle"}
    url, kwargs = channel._http.post.await_args.args[0], channel._http.post.await_args.kwargs
    assert url == "https://api.example.invalid/v1.0/robot/groupMessages/send"
    assert kwargs["json"]["openConversationId"] == "conversation-test"
    assert kwargs["json"]["robotCode"] == "robot-test"
    assert json.loads(kwargs["json"]["msgParam"])["text"] == "test result"


@pytest.mark.asyncio
async def test_success_requires_real_receipt_and_correct_robot_target():
    channel = _channel()
    channel._http.post.return_value = httpx.Response(200, json={"processQueryKey": "opaque+/send=handle"})
    result = await _send(channel)
    assert result == {"outcome": "delivered", "external_message_id": "opaque+/send=handle"}
    call = channel._http.post.await_args
    assert call.args[0].endswith("/v1.0/robot/oToMessages/batchSend")
    assert call.kwargs["json"]["robotCode"] == "robot-test"
    assert call.kwargs["json"]["userIds"] == ["staff-test"]
    assert json.loads(call.kwargs["json"]["msgParam"])["text"] == "test result"
    assert "idempotency_key" not in call.kwargs["json"]


@pytest.mark.parametrize("status,body,outcome", [
    (200, {}, "unknown"),
    (200, {"processQueryKey": "key", "invalidStaffIdList": ["staff-test"]}, "failed"),
    (200, {"processQueryKey": "key", "flowControlledStaffIdList": ["staff-test"]}, "failed"),
    (200, {"processQueryKey": "key", "filteredStaffIdList": ["staff-test"]}, "failed"),
    (200, {"processQueryKey": "key", "invalidStaffIdList": "invalid shape"}, "unknown"),
    (400, {"code": "unknown.send.result"}, "unknown"),
    (400, {"code": "invalidParameter.robotCode.invalid"}, "failed"),
    (400, {}, "unknown"), (429, {}, "failed"), (503, {}, "unknown"),
])
@pytest.mark.asyncio
async def test_platform_receipt_classification_is_conservative(status, body, outcome):
    channel = _channel()
    channel._http.post.return_value = httpx.Response(status, json=body)
    assert (await _send(channel))["outcome"] == outcome
    assert channel._http.post.await_count == 1


@pytest.mark.parametrize("error,outcome", [
    (httpx.ReadTimeout("test timeout"), "unknown"),
    (httpx.ConnectTimeout("test timeout"), "pending"),
    (httpx.ConnectError("test connection refused"), "pending"),
])
@pytest.mark.asyncio
async def test_transport_failure_does_not_retry_an_ambiguous_send(error, outcome):
    channel = _channel()
    channel._http.post.side_effect = error
    assert (await _send(channel))["outcome"] == outcome
    assert channel._http.post.await_count == 1


@pytest.mark.asyncio
async def test_unreachable_token_service_waits_before_asking_again():
    channel = _channel()
    channel._access_token = None
    channel._http.post.side_effect = httpx.ConnectError("test connection refused")
    assert await _send(channel) == {"outcome": "pending", "error_code": "DINGTALK_TOKEN_UNAVAILABLE"}
    assert (await _send(channel))["outcome"] == "pending"
    assert channel._http.post.await_count == 1


@pytest.mark.asyncio
async def test_refused_credentials_fail_instead_of_retrying_every_poll():
    channel = _channel()
    channel._access_token = None
    channel._http.post.return_value = httpx.Response(400, json={"code": "invalidClientIdOrSecret"})
    assert await _send(channel) == {"outcome": "failed", "error_code": "DINGTALK_CREDENTIAL_REJECTED"}
    assert channel._http.post.await_count == 1


@pytest.mark.asyncio
async def test_revoked_cached_token_is_replaced_once_but_a_fresh_one_is_not_retried():
    channel = _channel()
    channel._http.post.return_value = httpx.Response(401, json={})
    assert await _send(channel) == {"outcome": "pending", "error_code": "DINGTALK_TOKEN_EXPIRED"}
    assert channel._access_token is None
    channel._http.post.side_effect = [
        httpx.Response(200, json={"accessToken": "fake-new-token", "expireIn": 7200}),
        httpx.Response(401, json={}),
    ]
    assert (await _send(channel))["outcome"] == "failed"


@pytest.mark.asyncio
async def test_unsupported_file_never_requests_a_token_or_sends():
    channel = _channel()
    channel._access_token = None
    assert (await _send(channel, file_key="file-test"))["outcome"] == "failed"
    channel._http.post.assert_not_awaited()


@pytest.mark.parametrize("file_name", ["slides.pptx", "notes.txt", "report.docx"])
@pytest.mark.asyncio
async def test_group_file_result_uploads_the_original_file_to_the_group_space(tmp_path, file_name):
    channel = _channel()
    source = tmp_path / file_name
    source.write_bytes(b"file contents")
    channel._file_service = SimpleNamespace(
        upload_group_file=AsyncMock(return_value={"dentryId": "dentry-test"}),
    )

    result = await channel.send_persistent_result(
        chat_id="conversation-test",
        text=None,
        source_message_id="message-test",
        idempotency_key="delivery-test",
        file_path=str(source),
        is_direct_message=False,
        sender_staff_id="staff-test",
        share_mode="upload",
    )

    assert result == {
        "outcome": "delivered", "external_message_id": "dentry-test", "file_key": "dentry-test",
    }
    channel._file_service.upload_group_file.assert_awaited_once_with(
        conversation_id="conversation-test",
        sender_staff_id="staff-test",
        file_path=source,
        access_token="fake-token",
    )


@pytest.mark.asyncio
async def test_attachment_mode_keeps_the_file_in_the_group_chat(tmp_path):
    channel = _channel()
    source = tmp_path / "slides.pptx"
    source.write_bytes(b"pptx bytes")
    channel._file_service = SimpleNamespace(upload_media=AsyncMock(return_value="media-test"))
    channel._http.post.return_value = httpx.Response(200, json={"processQueryKey": "message-test"})

    result = await channel.send_persistent_result(
        chat_id="conversation-test",
        text=None,
        source_message_id="source-test",
        idempotency_key="delivery-test",
        file_path=str(source),
        file_name="slides.pptx",
        share_mode="attachment",
        is_direct_message=False,
    )

    assert result == {
        "outcome": "delivered", "external_message_id": "message-test", "file_key": "media-test",
    }
    channel._file_service.upload_media.assert_awaited_once_with(str(source), "file")
    request = channel._http.post.await_args
    assert request.args[0] == "https://api.example.invalid/v1.0/robot/groupMessages/send"
    assert request.kwargs["json"]["robotCode"] == "robot-test"
    assert request.kwargs["json"]["openConversationId"] == "conversation-test"
    assert request.kwargs["json"]["msgKey"] == "sampleFile"
    assert '"fileType": "pptx"' in request.kwargs["json"]["msgParam"]


@pytest.mark.parametrize("has_text", [False, True])
@pytest.mark.parametrize("field,error_code", [
    ("invalidStaffIdList", "DINGTALK_TARGET_INVALID"),
    ("flowControlledStaffIdList", "DINGTALK_RATE_LIMITED"),
    ("filteredStaffIdList", "DINGTALK_TARGET_FILTERED"),
])
@pytest.mark.asyncio
async def test_attachment_rejected_targets_are_not_reported_as_delivered(field, error_code, has_text):
    channel = _channel()
    channel._http.post.return_value = httpx.Response(200, json={
        "processQueryKey": "receipt-test", field: ["staff-test"],
    })

    result = await channel.send_persistent_result(
        chat_id="staff-test", text="caption" if has_text else None, source_message_id=None,
        idempotency_key="delivery-test", file_key="media-test", share_mode="attachment",
    )

    assert result == {"outcome": "failed", "error_code": error_code, "file_key": "media-test"}
    assert channel._http.post.await_count == 1


@pytest.mark.parametrize("retry_status", [200, 401])
@pytest.mark.asyncio
async def test_attachment_replaces_a_revoked_cached_token_once(retry_status):
    channel = _channel()
    channel._http.post.return_value = httpx.Response(401, json={})
    arguments = {
        "chat_id": "staff-test", "text": None, "source_message_id": None,
        "idempotency_key": "delivery-test", "file_key": "media-test", "share_mode": "attachment",
    }

    result = await channel.send_persistent_result(**arguments)

    assert result == {"outcome": "pending", "error_code": "DINGTALK_TOKEN_EXPIRED", "file_key": "media-test"}
    assert channel._access_token is None
    assert channel._http.post.await_count == 1
    channel._http.post.side_effect = [
        httpx.Response(200, json={"accessToken": "fake-new-token", "expireIn": 7200}),
        httpx.Response(retry_status, json={"processQueryKey": "receipt-test"} if retry_status == 200 else {}),
    ]

    result = await channel.send_persistent_result(**arguments)

    expected = {"outcome": "delivered", "external_message_id": "receipt-test"} if retry_status == 200 else {
        "outcome": "failed", "error_code": "DINGTALK_REJECTED",
    }
    assert result == {**expected, "file_key": "media-test"}
    assert channel._http.post.await_count == 3
    request = channel._http.post.await_args
    assert request.kwargs["headers"]["x-acs-dingtalk-access-token"] == "fake-new-token"


@pytest.mark.asyncio
async def test_claimed_input_precedes_media_download_and_never_falls_back():
    channel = _channel()
    channel.handle_file_message = AsyncMock()
    channel.handle_incoming_message = AsyncMock()
    callback = AsyncMock()
    channel.set_persistent_inbound_callback(callback)
    handler = DingTalkHandler(channel)
    await handler.process(SimpleNamespace(data=_callback(msgtype="file")))
    channel.handle_file_message.assert_not_awaited()
    channel.handle_incoming_message.assert_not_awaited()
    callback.assert_not_awaited()
    await handler.process(SimpleNamespace(data=_callback(
        conversationType="2", isInAtList=True, chatbotUserId="bot-test",
        atUsers=[{"dingtalkId": "bot-test"}],
    )))
    await asyncio.gather(*tuple(channel._background_tasks))
    group_event = callback.await_args.args[0]
    assert group_event.conversation_type == "2" and group_event.receiver_bot_mentioned is True
    assert channel.handle_file_message.await_count == 0
    assert channel.handle_incoming_message.await_count == 0
    await handler.process(SimpleNamespace(data=_callback()))
    await asyncio.gather(*channel._background_tasks)
    assert callback.await_count == 2
    event = callback.await_args_list[-1].args[0]
    assert event.expected_agent_id == "agent-dingtalk" and event.receiving_app_id == "app-test"
    channel.handle_incoming_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_claimed_route_rejects_whitelist_and_robot_identity_mismatch():
    channel = _channel()
    callback = AsyncMock()
    channel.set_persistent_inbound_callback(callback)
    channel.enqueue_persistent_event(_callback(senderStaffId="not-allowed"))
    channel.enqueue_persistent_event(_callback(robotCode="other-robot"))
    assert not channel._background_tasks
    callback.assert_not_awaited()


def _start_stream(monkeypatch, channel, start):
    http = channel._http
    monkeypatch.setattr(dingtalk_connect, "httpx", SimpleNamespace(AsyncClient=lambda: http))
    monkeypatch.setattr(dingtalk_connect, "DINGTALK_AVAILABLE", True)
    client = SimpleNamespace(start=start, websocket=None)
    monkeypatch.setattr(channel, "_initialize_stream_client", lambda: setattr(channel, "_client", client))
    return asyncio.create_task(channel.start())


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["cancel_start", "direct_stop", "overlap"])
async def test_stream_shutdown_interrupts_sdk_reconnect_backoff(monkeypatch, mode):
    channel = _channel()
    ready = asyncio.Event()
    backoff = asyncio.Event()
    release = asyncio.Event()
    events = []

    async def start():
        ready.set()
        try:
            try:
                await release.wait()
            finally:
                await asyncio.sleep(0)  # The WebSocket context exits before the SDK catches cancellation.
        except asyncio.CancelledError:
            backoff.set()
            await release.wait()  # The SDK retries network errors, including cancellation.
            events.append("reconnect")
        finally:
            events.append("exit")

    channel._http.aclose.side_effect = lambda: events.append("close")
    running = _start_stream(monkeypatch, channel, start)
    tasks = {running}
    try:
        await asyncio.wait_for(ready.wait(), timeout=1)
        if mode != "direct_stop":
            running.cancel()
        if mode != "cancel_start":
            tasks.add(asyncio.create_task(channel.stop()))
        await asyncio.wait_for(backoff.wait(), timeout=1)
        _, pending = await asyncio.wait(tasks, timeout=1)
        assert not pending
        await asyncio.gather(*tasks)
        await channel.stop()
        assert events == ["exit", "close"]
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        await channel.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_stream_shutdown_drains_after_stop_cancellation(monkeypatch, failure):
    channel = _channel()
    http = channel._http
    client = channel._client = SimpleNamespace(websocket=AsyncMock(), stop=AsyncMock())
    entered, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    logger = MagicMock()
    monkeypatch.setattr(dingtalk_connect, "logger", logger)

    async def supervise():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            draining.set()
            await release.wait()
            if failure:
                raise OSError("private detail")

    stream = channel._stream_task = asyncio.create_task(supervise())
    await asyncio.wait_for(entered.wait(), 2)
    stopping = asyncio.create_task(channel.stop())
    try:
        await asyncio.wait_for(draining.wait(), 2)
        for _ in range(2):
            stopping.cancel()
            await asyncio.sleep(0)
            assert not stopping.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(stopping, 2)
        assert stream.done() and channel._stream_task is None
        client.websocket.close.assert_awaited_once()
        client.stop.assert_awaited_once()
        http.aclose.assert_awaited_once()
        if failure:
            assert logger.warning.call_args.args[-1] == "OSError"
            assert "private detail" not in str(logger.warning.call_args_list)
    finally:
        release.set()
        await asyncio.gather(stopping, stream, return_exceptions=True)


@pytest.mark.asyncio
async def test_stream_shutdown_still_closes_http_if_sdk_ignores_cancellation(monkeypatch):
    monkeypatch.setattr(dingtalk_connect, "_STOP_CANCEL_TIMEOUT_SECONDS", 0.05)
    logger = MagicMock()
    monkeypatch.setattr(dingtalk_connect, "logger", logger)
    loop_errors = []
    monkeypatch.setattr(asyncio.get_running_loop(), "call_exception_handler", loop_errors.append)
    channel = _channel()
    http = channel._http
    ready = asyncio.Event()
    release = asyncio.Event()
    exited = asyncio.Event()

    async def start():
        ready.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue
        exited.set()
        raise RuntimeError("late SDK error")

    running = _start_stream(monkeypatch, channel, start)
    await asyncio.wait_for(ready.wait(), timeout=1)
    stopping = asyncio.create_task(channel.stop())
    try:
        _, pending = await asyncio.wait({running, stopping}, timeout=1)
        assert not pending
        await asyncio.gather(running, stopping)
        http.aclose.assert_awaited_once()
        assert not exited.is_set()
    finally:
        release.set()
        await asyncio.wait_for(exited.wait(), timeout=1)
        await asyncio.sleep(0)  # Let the SDK task's completion callbacks run.
        await asyncio.gather(running, stopping, return_exceptions=True)
    assert not loop_errors
    assert logger.warning.call_args.args[-1] == "RuntimeError"
    assert "late SDK error" not in str(logger.warning.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True], ids=["ordinary", "persistent"])
async def test_stop_drains_owned_background_tasks_before_closing_http(persistent):
    channel = _channel()
    started = asyncio.Event()
    cancelled = asyncio.Event()
    http_closed_after_cancel = []

    async def callback(_event):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async def close_http():
        http_closed_after_cancel.append(cancelled.is_set())

    if persistent:
        channel.set_persistent_inbound_callback(callback)
    else:
        channel.config.agent_id = ""
        channel.handle_incoming_message = callback
    channel._http.aclose.side_effect = close_http
    ack = await asyncio.wait_for(DingTalkHandler(channel).process(SimpleNamespace(data=_callback())), timeout=2)
    assert ack == (dingtalk_connect.AckMessage.STATUS_OK, "OK")
    await asyncio.wait_for(started.wait(), timeout=2)
    (task,) = channel._background_tasks

    await channel.stop()

    assert task.cancelled()
    assert http_closed_after_cancel == [True]
    assert not channel._background_tasks


@pytest.mark.asyncio
async def test_stop_gives_up_on_a_callback_that_ignores_cancellation(monkeypatch):
    monkeypatch.setattr(dingtalk_connect, "_STOP_CANCEL_TIMEOUT_SECONDS", 0.05, raising=False)
    channel = _channel()
    started = asyncio.Event()
    release = asyncio.Event()
    http_closed = []

    async def callback(_event):
        started.set()
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass

    async def close_http():
        http_closed.append(True)

    channel.set_persistent_inbound_callback(callback)
    channel._http.aclose.side_effect = close_http
    channel.enqueue_persistent_event(_callback())
    task = next(iter(channel._background_tasks))
    await started.wait()

    stop_task = asyncio.create_task(channel.stop())
    try:
        await asyncio.wait({stop_task}, timeout=2.0)

        assert stop_task.done()
        assert http_closed == [True]
        assert not channel._background_tasks
        assert not task.done()
    finally:
        release.set()
        await stop_task


@pytest.mark.asyncio
async def test_stop_refuses_new_callbacks_while_draining():
    channel = _channel()
    started = asyncio.Event()
    events = []

    async def callback(event):
        if event.message_id == "late":
            events.append("unexpected delivery")
            return
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            owned = set(channel._background_tasks)
            channel.enqueue_persistent_event(_callback(msgId="late"))
            events.append("rejected" if owned == channel._background_tasks else "scheduled")

    async def close_http():
        events.append("closed")

    channel.set_persistent_inbound_callback(callback)
    channel._http.aclose.side_effect = close_http
    channel.enqueue_persistent_event(_callback())
    await started.wait()

    await channel.stop()

    assert events == ["rejected", "closed"]
    assert not channel._background_tasks


def _register_handler(channel):
    channel._initialize_stream_client()
    return channel._client.callback_handler_map[dingtalk_connect.ChatbotMessage.TOPIC]


@pytest.mark.asyncio
@pytest.mark.parametrize("persistent", [False, True])
async def test_retired_sdk_callbacks_do_not_reach_the_host_after_stop_or_restart(persistent):
    channel = _channel()
    host = AsyncMock()
    if persistent:
        channel.set_persistent_inbound_callback(host)
    else:
        channel.config.agent_id = ""
        channel.handle_incoming_message = host
    old = _register_handler(channel)
    frame = dingtalk_connect.CallbackMessage()
    frame.headers.message_id = "frame-id"
    frame.data = _callback()
    acks = []

    async def stop_stream():
        try:
            await asyncio.Event().wait()
        finally:
            acks.append(await old.raw_process(frame))

    async def close_http():
        acks.append(await old.raw_process(frame))

    channel._http.aclose.side_effect = close_http
    channel._stream_task = asyncio.create_task(stop_stream())
    await asyncio.sleep(0)
    await channel.stop()
    acks.append(await old.raw_process(frame))
    current = _register_handler(channel)
    acks.append(await old.raw_process(frame))
    await asyncio.gather(*tuple(channel._background_tasks))
    host.assert_not_awaited()
    assert [ack.code for ack in acks] == [500] * 4
    assert all(ack.headers.message_id == "frame-id" for ack in acks)
    assert (await current.raw_process(frame)).code == 200
    await asyncio.gather(*tuple(channel._background_tasks))
    host.assert_awaited_once()
    await channel.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("persist_error", [False, True])
async def test_old_download_finishing_after_restart_cannot_dispatch_or_reply(persist_error):
    channel = _channel()
    channel.config.agent_id = ""
    old = _register_handler(channel)
    entered, release = asyncio.Event(), asyncio.Event()

    async def download(*args):
        entered.set()
        await release.wait()
        if persist_error:
            raise dingtalk_connect.AttachmentPersistError("unavailable")
        return "old file", [{"name": "old"}]

    channel.handle_file_message = download
    channel.handle_incoming_message = AsyncMock()
    channel.send_attachment_error_reply = AsyncMock()
    frame = SimpleNamespace(data=_callback(msgtype="file"))
    pending = asyncio.create_task(old.process(frame))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        await channel.stop()
        current = _register_handler(channel)
    finally:
        release.set()
        await asyncio.gather(pending)
    await asyncio.gather(*tuple(channel._background_tasks))
    assert pending.result()[0] == 500
    channel.handle_incoming_message.assert_not_awaited()
    channel.send_attachment_error_reply.assert_not_awaited()
    channel.handle_file_message = AsyncMock(return_value=("new file", [{"name": "new"}]))
    assert (await current.process(frame))[0] == 200
    assert (await current.process(frame))[0] == 200
    await asyncio.gather(*tuple(channel._background_tasks))
    channel.handle_incoming_message.assert_awaited_once()
    assert channel.handle_incoming_message.await_args.args[0].content == "new file"
    await channel.stop()


def test_routing_keys_keep_the_default_app_on_the_legacy_key():
    router = MagicMock(spec=RobotMessageRouter)
    ordinary = DingTalkChannel(DingTalkConfig(client_id="ordinary"), router)
    converted = DingTalkChannel(DingTalkConfig(client_id="converted", agent_id="agent-a", is_default=True), router)
    other = DingTalkChannel(DingTalkConfig(client_id="other", agent_id="agent-b", is_default=False), router)
    assert ordinary.app_id == converted.app_id == "default" and other.app_id == "other"
    assert converted.persistent_app_id == "converted"


def _upload_service(channel, **options):
    return DingTalkFileService(
        client_id="robot-test", get_token_func=channel._get_access_token, http_client=channel._http,
        api_base="https://api.example.invalid", oapi_base="https://oapi.example.invalid", **options,
    )


@pytest.mark.asyncio
async def test_attachment_closes_local_file_before_posting_media_and_receipt(tmp_path, monkeypatch):
    channel = _channel()
    channel._file_service = _upload_service(channel)
    source = tmp_path / "report.pdf"
    content = b"report\x00data"
    source.write_bytes(content)
    streams = []
    owner = threading.get_ident()

    def track_open(*args):
        stream = open(*args)
        streams.append(stream)
        return stream

    async def post(url, **kwargs):
        assert threading.get_ident() == owner
        if "files" in kwargs:
            assert len(streams) == 1 and streams[0].closed
            assert url == "https://oapi.example.invalid/media/upload?access_token=fake-token"
            assert kwargs["files"] == {"media": ("report.pdf", content, "application/pdf")}
            assert kwargs["data"] == {"type": "file"}
            return httpx.Response(200, json={"media_id": "media-test"})
        assert kwargs["json"]["openConversationId"] == "conversation-test"
        assert json.loads(kwargs["json"]["msgParam"])["mediaId"] == "media-test"
        return httpx.Response(200, json={"processQueryKey": "message-test"})

    monkeypatch.setattr(dingtalk_file_service, "open", track_open, raising=False)
    channel._http.post.side_effect = post
    result = await channel.send_persistent_result(
        chat_id="conversation-test", text=None, source_message_id=None, idempotency_key="delivery-test",
        file_path=str(source), share_mode="attachment", is_direct_message=False,
    )
    assert result == {"outcome": "delivered", "external_message_id": "message-test", "file_key": "media-test"}
    assert channel._http.post.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["attachment", "upload"])
async def test_cancel_during_local_read_closes_source_without_posting(tmp_path, monkeypatch, mode):
    channel = _channel()
    channel._file_service = _upload_service(channel)
    source = tmp_path / "report.pdf"
    source.write_bytes(b"file")
    loop = asyncio.get_running_loop()
    owner = threading.get_ident()
    entered, closed = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    readers = []

    def pause():
        readers.append(threading.get_ident())
        loop.call_soon_threadsafe(entered.set)
        if readers[-1] != owner:
            assert release.wait(3)

    @contextmanager
    def media_stream(*args):
        try:
            with open(*args) as stream:
                pause()
                yield stream
        finally:
            loop.call_soon_threadsafe(closed.set)

    def read(fd, size):
        if not readers:
            pause()
        return os.read(fd, size)

    def close(fd):
        os.close(fd)
        loop.call_soon_threadsafe(closed.set)

    local_os = SimpleNamespace(**vars(os))
    local_os.read, local_os.close = read, close
    monkeypatch.setattr(dingtalk_file_service, "os", local_os)
    monkeypatch.setattr(dingtalk_file_service, "open", media_stream, raising=False)
    task = asyncio.create_task(channel.send_persistent_result(
        chat_id="conversation-test", text=None, source_message_id=None, idempotency_key="delivery-test",
        file_path=str(source), share_mode=mode, is_direct_message=False, sender_staff_id="staff-test",
    ))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert readers[0] != owner
        assert not task.done()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.wait_for(closed.wait(), 2)
    channel._http.post.assert_not_awaited()
    channel._http.put.assert_not_awaited()


@pytest.mark.asyncio
async def test_media_source_and_token_checks_precede_read(tmp_path, monkeypatch):
    channel = _channel()
    channel._get_access_token = AsyncMock(return_value=None)
    service = _upload_service(channel)
    reader = MagicMock(side_effect=OSError("unreadable"))
    monkeypatch.setattr(dingtalk_file_service, "open", reader, raising=False)
    source = tmp_path / "missing.png"
    assert await service.upload_media(str(source), "image") is None
    channel._get_access_token.assert_not_awaited()
    source.touch()
    assert await service.upload_media(str(source), "image") is None
    reader.assert_not_called()
    channel._get_access_token.return_value = "token"
    assert await service.upload_media(str(source), "image") is None
    reader.assert_called_once_with(str(source), "rb")
    channel._http.post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["oversize", "truncated", "grew", "missing"])
async def test_invalid_group_source_does_not_start_upload(tmp_path, monkeypatch, case):
    channel = _channel()
    service = _upload_service(channel, max_download_size=4)
    source = tmp_path / "report.txt"
    if case != "missing":
        source.write_bytes(b"large" if case == "oversize" else b"ok")
    if case in {"truncated", "grew"}:
        local_os = SimpleNamespace(**vars(os))
        local_os.read = MagicMock(side_effect=[b"o" if case == "truncated" else b"ok!", b""])
        monkeypatch.setattr(dingtalk_file_service, "os", local_os)
    with pytest.raises(dingtalk_file_service.DingTalkFileUploadError) as error:
        await service.upload_group_file(conversation_id="group", sender_staff_id="staff", file_path=source)
    assert error.value.code == ("DINGTALK_UPLOAD_FAILED" if case == "oversize" else "OUTPUT_FILE_INVALID")
    channel._http.post.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("custom_signed_upload", [False, True])
async def test_group_space_upload_runs_precheck_signed_put_and_commit(tmp_path, custom_signed_upload, monkeypatch):
    owner = threading.get_ident()
    md5 = dingtalk_file_service.hashlib.md5

    def digest(data):
        assert threading.get_ident() != owner
        return md5(data)

    monkeypatch.setattr(dingtalk_file_service, "hashlib", SimpleNamespace(md5=digest))
    source = tmp_path / "slides.pptx"
    content = b"pptx bytes"
    source.write_bytes(content)
    http = AsyncMock(spec=httpx.AsyncClient)
    http.put.return_value = httpx.Response(200)
    http.post.side_effect = [
        httpx.Response(200, json={"result": {"unionid": "union-test"}}),
        httpx.Response(200, json={"space": {"spaceId": "space-test"}}),
        httpx.Response(200, json={
            "uploadKey": "upload-test",
            "headerSignatureInfo": {
                "resourceUrls": ["https://oss.aliyuncs.com/signed-upload"],
                "headers": {"x-oss-signature": "signed"},
            },
        }),
        httpx.Response(200, json={"dentry": {"id": "dentry-test", "uuid": "uuid-test"}}),
    ]
    signed_upload = AsyncMock()
    service = DingTalkFileService(
        client_id="robot-test",
        get_token_func=AsyncMock(return_value="token-test"),
        http_client=http,
        api_base="https://api.dingtalk.com",
        oapi_base="https://oapi.dingtalk.com",
        signed_upload=signed_upload if custom_signed_upload else None,
    )

    result = await service.upload_group_file(
        conversation_id="conversation-test",
        sender_staff_id="staff-test",
        file_path=source,
    )

    assert result == {"dentryId": "dentry-test", "dentryUuid": "uuid-test"}
    upload_call = http.post.await_args_list[2]
    upload_body = upload_call.kwargs["json"]
    assert upload_body["option"]["preCheckParam"] == {
        "md5": "57711f9ddb417149cf1c69fd210fbd71",
        "size": len(content),
        "parentId": "0",
        "name": "slides.pptx",
    }
    if custom_signed_upload:
        signed_upload.assert_awaited_once_with(
            "https://oss.aliyuncs.com/signed-upload",
            {"x-oss-signature": "signed"},
            content,
        )
        http.put.assert_not_awaited()
    else:
        http.put.assert_awaited_once_with(
            "https://oss.aliyuncs.com/signed-upload",
            content=content,
            headers={"x-oss-signature": "signed"},
        )


@pytest.mark.asyncio
async def test_group_space_upload_uses_the_group_root_dentry_protocol(tmp_path, monkeypatch):
    digest = MagicMock(side_effect=AssertionError("root dentry uploads do not need a digest"))
    monkeypatch.setattr(dingtalk_file_service, "hashlib", SimpleNamespace(md5=digest))
    source = tmp_path / "deck.pptx"
    content = b"pptx bytes"
    source.write_bytes(content)
    http = AsyncMock(spec=httpx.AsyncClient)
    http.post.side_effect = [
        httpx.Response(200, json={"result": {"unionid": "union-test"}}),
        httpx.Response(200, json={"space": {"spaceId": "space-test", "rootDentryUuid": "root-test"}}),
        httpx.Response(200, json={
            "uploadKey": "upload-test",
            "headerSignatureInfo": {
                "resourceUrls": ["https://oss.aliyuncs.com/signed-upload"],
                "headers": {"x-oss-signature": "signed"},
            },
        }),
        httpx.Response(200, json={"dentry": {"id": "dentry-test", "uuid": "uuid-test"}}),
    ]
    service = DingTalkFileService(
        client_id="robot-test",
        get_token_func=AsyncMock(return_value="token-test"),
        http_client=http,
        api_base="https://api.dingtalk.com",
        oapi_base="https://oapi.dingtalk.com",
        signed_upload=AsyncMock(),
    )

    result = await service.upload_group_file(
        conversation_id="conversation-test", sender_staff_id="staff-test", file_path=source,
    )

    upload_call = http.post.await_args_list[2]
    assert upload_call.args[0] == "https://api.dingtalk.com/v2.0/storage/spaces/files/root-test/uploadInfos/query"
    assert upload_call.kwargs["json"]["option"]["preCheckParam"] == {
        "size": len(content), "name": "deck.pptx",
    }
    commit_call = http.post.await_args_list[3]
    assert commit_call.args[0] == "https://api.dingtalk.com/v2.0/storage/spaces/files/root-test/commit"
    digest.assert_not_called()
    assert result["dentryId"] == "dentry-test"
