# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""Tests for DingTalkChannel file upload and download functionality."""

import asyncio
import json
import os
import tempfile
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import httpx
from e2a.message import Message, EventType

from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
    DingTalkChannel,
    DingTalkConfig,
    DingTalkHandler,
    _file_path_key,
)
from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_file_service import DingTalkFileService
from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.errors import AttachmentPersistError


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------

def _make_channel() -> DingTalkChannel:
    """Create a DingTalkChannel instance for testing."""
    config = DingTalkConfig(
        enabled=True,
        client_id="test_client_id",
        client_secret="test_client_secret",
        allow_from=["test_user"],
        enable_file_upload=True,
        enable_file_download=True,
        max_download_size=20 * 1024 * 1024,
        download_timeout=60,
        workspace_dir="",
        # 模拟 app_gateway 从 config.yaml 加载并兜底官方域名
        api_base="https://api.dingtalk.com",
        oapi_base="https://oapi.dingtalk.com",
    )
    router = MagicMock(spec=RobotMessageRouter)
    ch = DingTalkChannel(config, router)
    setattr(ch, '_http', MagicMock(spec=httpx.AsyncClient))
    setattr(ch, '_file_service', MagicMock(spec=DingTalkFileService))
    setattr(ch, '_access_token', "test_token")
    return ch


def _make_file_message(file_paths: list[str]) -> Message:
    """Create a file message for testing."""
    files = [{"path": path, "name": os.path.basename(path)} for path in file_paths]
    return Message(
        id="test_request_id",
        type="req",
        channel_id="dingtalk",
        session_id="test_session",
        params={},
        payload={"event_type": "chat.file", "files": files},
        metadata={
            "dingtalk_sender_id": "test_user",
            "dingtalk_chat_id": "test_chat",
            "conversation_type": "1",
            "conversation_id": "test_conv",
        },
        timestamp=0,
        ok=True,
        req_method="chat_send",
    )


def test_dingtalk_detection_resolves_each_candidate_once(tmp_path, monkeypatch):
    report = tmp_path / "report.pdf"
    report.touch()
    text = f'"{report}" and {report} and "report.pdf"'
    realpath = os.path.realpath
    probes = Counter()

    def count_probes(path, *args, **kwargs):
        probes[os.fspath(path)] += 1
        return realpath(path, *args, **kwargs)

    channel = _make_channel()
    monkeypatch.setattr(os.path, "realpath", count_probes)
    assert channel._detect_workspace_files(text, str(tmp_path)) == [str(report)]
    assert probes[str(report)] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("conversation_type", ["1", "2"])
async def test_final_delivers_only_unsent_files_to_the_original_chat(tmp_path, conversation_type):
    channel = _make_channel()
    channel.config.workspace_dir = str(tmp_path)
    channel._get_access_token = AsyncMock(return_value="test_token")
    upload = channel._file_service.upload_media = AsyncMock(return_value="media_id")
    channel._http.post = AsyncMock(return_value=MagicMock(status_code=200))
    report = tmp_path / "report.pdf"
    picture = tmp_path / "picture.png"
    report.touch()
    picture.touch()
    explicit = _make_file_message([str(report)])
    explicit.metadata["conversation_type"] = conversation_type
    await channel.send(explicit)

    final = Message(
        id=explicit.id, type="event", event_type=EventType.CHAT_FINAL, channel_id="dingtalk",
        session_id=explicit.session_id, metadata=explicit.metadata, timestamp=1, ok=True, params={},
        payload={"content": 'See "report.pdf" and "picture.png" and "picture.png"'},
    )
    await channel.send(final)
    await channel.send(final)

    assert [call.args for call in upload.await_args_list] == [(str(report), "file"), (str(picture), "image")]
    requests = [call.kwargs["json"] for call in channel._http.post.await_args_list]
    assert [data["msgKey"] for data in requests] == [
        "sampleFile", "sampleMarkdown", "sampleImageMsg", "sampleMarkdown",
    ]
    if conversation_type == "2":
        assert all(data["openConversationId"] == "test_conv" for data in requests)
    else:
        assert all(data["userIds"] == ["test_user"] for data in requests)
    assert final.event_type == EventType.CHAT_FINAL
    assert "files" not in final.payload


@pytest.mark.asyncio
async def test_media_and_fallback_share_delivery_only_within_the_same_request(tmp_path):
    channel = _make_channel()
    channel.config.workspace_dir = str(tmp_path)
    channel._get_access_token = AsyncMock(return_value="test_token")
    channel._send_audio = AsyncMock()
    audio = tmp_path / "voice.mp3"
    audio.touch()
    media = _make_file_message([str(audio)])
    media.payload["event_type"] = "chat.media"
    await channel.send(media)

    await channel._send_fallback_files(media, '"voice.mp3"')
    channel._send_audio.assert_awaited_once()
    channel._get_access_token.assert_awaited_once()

    other = _make_file_message([])
    other.id = "another_request"
    await channel._send_fallback_files(other, '"voice.mp3"')
    assert [call.args[0].file_path for call in channel._send_audio.await_args_list] == [
        str(audio), str(audio),
    ]


@pytest.mark.asyncio
async def test_disabled_upload_sends_only_the_final_text(tmp_path):
    channel = _make_channel()
    channel.config.workspace_dir = str(tmp_path)
    channel.config.send_file_allowed = False
    channel._get_access_token = AsyncMock(return_value="test_token")
    channel._send_http_request = AsyncMock()
    channel._send_file = AsyncMock()
    report = tmp_path / "report.pdf"
    report.touch()
    await channel.send(_make_file_message([str(report)]))
    final = _make_file_message([])
    final.payload = {"event_type": "chat.final", "content": 'See "report.pdf"'}
    await channel.send(final)

    channel._send_http_request.assert_awaited_once()
    channel._send_file.assert_not_awaited()
    assert not channel._sent_file_paths_by_req


@pytest.mark.asyncio
async def test_fallback_retries_failed_file_but_not_its_successful_sibling(tmp_path):
    channel = _make_channel()
    channel.config.workspace_dir = str(tmp_path)
    channel._get_access_token = AsyncMock(return_value="test_token")
    channel._send_file = AsyncMock(side_effect=[RuntimeError("upload failed"), None, None])
    channel._send_file_notification = AsyncMock()
    for name in ("first.pdf", "second.pdf"):
        (tmp_path / name).touch()
    msg = _make_file_message([])
    text = 'See "first.pdf" and "second.pdf"'
    await channel._send_fallback_files(msg, text)
    await channel._send_fallback_files(msg, text)

    assert [call.args[0].file_name for call in channel._send_file.await_args_list] == [
        "first.pdf", "second.pdf", "first.pdf",
    ]
    channel._send_file_notification.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["chat.file", "chat.media", "chat.final"])
async def test_notification_failure_allows_later_files_and_retry_of_only_failed_file(tmp_path, event_type):
    channel = _make_channel()
    channel.config.workspace_dir = str(tmp_path)
    channel._get_access_token = AsyncMock(return_value="test_token")
    first, second = tmp_path / "first.pdf", tmp_path / "second.png"
    first.touch()
    second.touch()
    msg = _make_file_message([str(first), str(second)])
    msg.payload["event_type"] = event_type
    ok = httpx.Response(200)
    responses = [httpx.Response(503, text="notice unavailable"), ok, ok]
    if event_type == "chat.final":
        msg.metadata["conversation_type"] = "2"
        msg.payload = {"event_type": event_type, "content": 'See "first.pdf" and "second.png"'}
        responses.insert(0, ok)
    upload = channel._file_service.upload_media = AsyncMock(side_effect=[None, "picture", "retry"])
    channel._http.post = AsyncMock(side_effect=responses)

    with pytest.raises(Exception, match="notice unavailable"):
        await channel.send(msg)

    assert [call.args for call in upload.await_args_list] == [(str(first), "file"), (str(second), "image")]
    requests = [call.kwargs["json"] for call in channel._http.post.await_args_list]
    if event_type == "chat.final":
        assert all(data["openConversationId"] == "test_conv" for data in requests)
        assert json.loads(requests.pop(0)["msgParam"])["text"] == msg.payload["content"]
    else:
        assert all(data["userIds"] == ["test_user"] for data in requests)
    assert [data["msgKey"] for data in requests] == ["sampleMarkdown", "sampleImageMsg"]
    assert "first.pdf" in json.loads(requests[0]["msgParam"])["text"]
    assert json.loads(requests[1]["msgParam"]) == {"photoURL": "picture"}

    retry = _make_file_message([str(first), str(second)])
    retry.metadata = msg.metadata
    await channel.send(retry)
    assert [call.args for call in upload.await_args_list[2:]] == [(str(first), "file")]
    assert channel._http.post.await_args.kwargs["json"]["msgKey"] == "sampleFile"


@pytest.mark.asyncio
async def test_notification_failure_preserves_first_error_after_batch_cleanup(tmp_path):
    channel = _make_channel()
    channel._get_access_token = AsyncMock(return_value="test_token")
    channel._sent_file_paths_by_req = {str(i): {"old"} for i in range(100)}
    files = [tmp_path / name for name in ("one.pdf", "two.pdf", "three.pdf")]
    for file in files:
        file.touch()
    msg = _make_file_message([str(file) for file in files])
    channel._file_service.upload_media = AsyncMock(side_effect=[None, None, "third"])
    first_error = httpx.ReadTimeout("first notice")
    channel._http.post = AsyncMock(side_effect=[first_error, httpx.ConnectError("second notice"), httpx.Response(200)])

    with pytest.raises(httpx.ReadTimeout) as caught:
        await channel.send(msg)

    assert caught.value is first_error
    assert [call.kwargs["json"]["msgKey"] for call in channel._http.post.await_args_list] == [
        "sampleMarkdown", "sampleMarkdown", "sampleFile",
    ]
    assert len(channel._sent_file_paths_by_req) == 51
    assert channel._sent_file_paths_by_req[msg.id] == {_file_path_key(str(files[2]))}


@pytest.mark.asyncio
@pytest.mark.parametrize("prior_failure", [False, True])
async def test_notification_failure_never_masks_cancellation(tmp_path, prior_failure):
    channel = _make_channel()
    channel._get_access_token = AsyncMock(return_value="test_token")
    files = [tmp_path / name for name in ("one.pdf", "two.pdf", "three.pdf")]
    for file in files:
        file.touch()
    upload = channel._file_service.upload_media = AsyncMock(return_value=None)
    errors = [httpx.ConnectError("first notice")] if prior_failure else []
    channel._http.post = AsyncMock(side_effect=[*errors, asyncio.CancelledError()])

    with pytest.raises(asyncio.CancelledError):
        await channel.send(_make_file_message([str(file) for file in files]))

    assert upload.await_count == channel._http.post.await_count == len(errors) + 1
    assert not channel._sent_file_paths_by_req


@pytest.mark.asyncio
async def test_file_delivered_during_token_refresh_is_not_sent_twice(tmp_path):
    channel = _make_channel()
    report = tmp_path / "report.pdf"
    report.touch()
    msg = _make_file_message([str(report)])

    async def refresh_token():
        channel._sent_file_paths_by_req[msg.id] = {_file_path_key(str(report))}
        return "test_token"

    channel._get_access_token = refresh_token
    channel._send_file = AsyncMock()
    await channel.send(msg)
    channel._send_file.assert_not_awaited()


@pytest.mark.asyncio
async def test_refresh_rechecks_later_files_before_sending(tmp_path):
    channel = _make_channel()
    first, second = tmp_path / "first.pdf", tmp_path / "second.pdf"
    first.touch()
    second.touch()
    msg = _make_file_message([str(first), str(second)])

    async def refresh_token():
        channel._sent_file_paths_by_req[msg.id] = {_file_path_key(str(second))}
        return "test_token"

    channel._get_access_token = AsyncMock(side_effect=refresh_token)
    channel._send_file = AsyncMock()
    await channel.send(msg)
    channel._get_access_token.assert_awaited_once()
    channel._send_file.assert_awaited_once()
    assert channel._send_file.await_args.args[0].file_path == str(first)


# ---------------------------------------------------------------------------
# Test 1: File Upload Success
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_image_file_success():
    """Test successful image file upload and send."""
    ch = _make_channel()
    
    file_service = getattr(ch, '_file_service')
    http_client = getattr(ch, '_http')
    
    file_service.upload_media = AsyncMock(return_value="test_media_id_123")

    # Mock HTTP client response
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.text = '{"errcode": 0}'
    http_client.post = AsyncMock(return_value=mock_response)

    # Create temporary image file
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(b"\x89PNG\r\n\x1a\n")  # PNG magic number
        tmp_path = f.name

    try:
        msg = _make_file_message([tmp_path])
        await ch.send(msg)

        # Verify upload was called
        file_service.upload_media.assert_called_once()
        
        # Verify one token request and one media send request were made.
        posted_urls = [call.args[0] for call in http_client.post.await_args_list]
        assert posted_urls == [
            "https://api.dingtalk.com/v1.0/oauth2/accessToken",
            "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend",
        ]
        call_args = http_client.post.await_args_list[-1]
        assert call_args[0][0] == "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
        
        # Verify request body
        request_data = call_args[1]["json"]
        assert request_data["robotCode"] == "test_client_id"
        assert request_data["msgKey"] == "sampleImageMsg"
        
        msg_param = json.loads(request_data["msgParam"])
        assert msg_param["photoURL"] == "test_media_id_123"
        
    finally:
        os.unlink(tmp_path)


# ---------------------------------------------------------------------------
# Test 2: File Download Success
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_handle_picture_message_success():
    """Test successful picture message download."""
    ch = _make_channel()

    file_service = getattr(ch, '_file_service')
    file_service.download_image = AsyncMock(return_value={
    "path": "/tmp/test_image.png",
    "name": "test_image.png",
    "size": 1024,
    "mime_type": "image/png",
    "download_code": "test_download_code",
    "file_category": "image",
})

    raw_data = {
        "content": {
            "downloadCode": "test_download_code",
        },
        "msgId": "test_msg_id",
    }

    content, files = await ch.handle_picture_message(
        raw_data, "test_user", "test_conv", "1"
    )

    # Verify download was called
    file_service.download_image.assert_called_once_with(
        "test_download_code", "test_msg_id"
    )
    
    # Verify return values
    assert content == "[图片]"
    assert files is not None
    assert len(files) == 1
    assert files[0]["name"] == "test_image.png"
    assert files[0]["mime_type"] == "image/png"


# ---------------------------------------------------------------------------
# Test 3: File Download Disabled
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_handle_picture_message_disabled():
    """Test picture message handling when download is disabled."""
    config = DingTalkConfig(
        enabled=True,
        client_id="test_client_id",
        client_secret="test_client_secret",
        allow_from=["test_user"],
        enable_file_download=False,  # Download disabled
        # 模拟 app_gateway 从 config.yaml 加载并兜底官方域名
        api_base="https://api.dingtalk.com",
        oapi_base="https://oapi.dingtalk.com",
    )
    router = MagicMock(spec=RobotMessageRouter)
    ch = DingTalkChannel(config, router)

    raw_data = {
        "content": {
            "downloadCode": "test_download_code",
        },
        "msgId": "test_msg_id",
    }

    content, files = await ch.handle_picture_message(
        raw_data, "test_user", "test_conv", "1"
    )

    # Verify no download was attempted
    assert content == "[图片: 文件下载功能已禁用]"
    assert files is None


# ---------------------------------------------------------------------------
# Media message handlers (picture / audio / video)
# ---------------------------------------------------------------------------

_MEDIA_HANDLERS = (
    ("handle_picture_message", "图片", "download_image"),
    ("handle_audio_message", "音频", "download_audio"),
    ("handle_video_message", "视频", "download_video"),
)


def _media_downloader(ch: DingTalkChannel, downloader_name: str, **kwargs) -> AsyncMock:
    """Attach an async downloader stub to the channel's file service."""
    downloader = AsyncMock(**kwargs)
    setattr(getattr(ch, "_file_service"), downloader_name, downloader)
    return downloader


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler_name", "label", "downloader_name"), _MEDIA_HANDLERS)
@pytest.mark.parametrize(("case", "reason"), [
    ("disabled", "文件下载功能已禁用"),
    ("no_service", "文件服务未初始化"),
    ("no_code", "缺少下载码"),
    ("download_failed", "下载失败"),
])
async def test_media_message_stops_before_downloading(
        handler_name, label, downloader_name, case, reason,
):
    ch = _make_channel()
    downloader = _media_downloader(ch, downloader_name, return_value={"name": "media"})
    raw_data = {"content": {"downloadCode": "code"}, "msgId": "msg"}
    if case == "disabled":
        ch.config.enable_file_download = False
    elif case == "no_service":
        ch._file_service = None
    elif case == "no_code":
        raw_data = {"content": {}, "msgId": "msg"}
    else:
        downloader.return_value = None

    result = await getattr(ch, handler_name)(raw_data, "test_user", "test_conv", "1")

    assert result == (f"[{label}: {reason}]", None)
    if case == "download_failed":
        downloader.assert_awaited_once_with("code", "msg")
    else:
        downloader.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler_name", "label", "downloader_name"), _MEDIA_HANDLERS)
@pytest.mark.parametrize(("content_extra", "duration_suffix"), [
    ({}, ""),
    ({"duration": 0}, ""),
    ({"duration": None}, ""),
    ({"duration": False}, ""),
    ({"duration": ""}, ""),
    ({"duration": 1200}, " 1.2s"),
    ({"duration": 1500}, " 1.5s"),
])
async def test_media_message_returns_the_downloaded_file(
        handler_name, label, downloader_name, content_extra, duration_suffix,
):
    ch = _make_channel()
    file_info = {"path": "/tmp/media", "name": "media", "size": 3, "mime_type": "image/png"}
    downloader = _media_downloader(ch, downloader_name, return_value=file_info)
    raw_data = {"content": {"downloadCode": "code", **content_extra}, "msgId": "msg"}

    content, files = await getattr(ch, handler_name)(raw_data, "test_user", "test_conv", "1")

    expected = "[图片]" if label == "图片" else f"[{label}{duration_suffix}]"
    assert content == expected
    assert files == [file_info]
    downloader.assert_awaited_once_with("code", "msg")


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler_name", "label", "downloader_name"), _MEDIA_HANDLERS)
async def test_media_message_falls_back_to_the_sender_id(
        handler_name, label, downloader_name,
):
    ch = _make_channel()
    downloader = _media_downloader(ch, downloader_name, return_value={"name": "media"})

    await getattr(ch, handler_name)({"content": {"downloadCode": "code"}}, "test_user", "test_conv", "1")

    downloader.assert_awaited_once_with("code", "test_user")


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler_name", "label", "downloader_name"), _MEDIA_HANDLERS)
async def test_media_message_uses_only_its_own_downloader(
        handler_name, label, downloader_name,
):
    ch = _make_channel()
    downloaders = {
        name: _media_downloader(ch, name, return_value={"name": "media"})
        for name in ("download_image", "download_audio", "download_video")
    }

    await getattr(ch, handler_name)(
        {"content": {"downloadCode": "code"}, "msgId": "msg"}, "test_user", "test_conv", "1",
    )

    assert {name: mock.await_count for name, mock in downloaders.items()} == {
        name: (1 if name == downloader_name else 0) for name in downloaders
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(("handler_name", "label", "downloader_name"), _MEDIA_HANDLERS)
async def test_media_message_propagates_persist_failure(
        handler_name, label, downloader_name,
):
    ch = _make_channel()
    _media_downloader(ch, downloader_name, side_effect=AttachmentPersistError("unreachable"))

    with pytest.raises(AttachmentPersistError):
        await getattr(ch, handler_name)(
            {"content": {"downloadCode": "code"}, "msgId": "msg"}, "test_user", "test_conv", "1",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("msgtype", "downloader_name", "expected"), [
    ("picture", "download_image", "[图片]"),
    ("audio", "download_audio", "[音频 1.5s]"),
    ("voice", "download_audio", "[音频 1.5s]"),
    ("video", "download_video", "[视频 1.5s]"),
])
async def test_inbound_dispatch_downloads_media_for_each_message_type(msgtype, downloader_name, expected):
    ch = _make_channel()
    file_info = {"path": "/tmp/media", "name": "media", "size": 3}
    downloader = _media_downloader(ch, downloader_name, return_value=file_info)
    ch.handle_incoming_message = AsyncMock()
    handler = DingTalkHandler(ch)

    await handler.process(SimpleNamespace(data={
        "conversationType": "1",
        "conversationId": "test_conv",
        "msgtype": msgtype,
        "msgId": f"msg-{msgtype}",
        "senderStaffId": "test_user",
        "senderId": "opaque",
        "senderNick": "Tester",
        "sessionWebhook": "https://example.invalid/temporary",
        "content": {"downloadCode": "code", "duration": 1500},
    }))
    await asyncio.gather(*tuple(ch._background_tasks))

    downloader.assert_awaited_once_with("code", f"msg-{msgtype}")
    inbound = ch.handle_incoming_message.await_args.args[0]
    assert inbound.content == expected
    assert inbound.files == [file_info]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
