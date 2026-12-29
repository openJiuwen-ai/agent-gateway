# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Tests for WecomChannel file functionality."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
from agent_gateway.channel_manager.im_platforms.errors import AttachmentPersistError
from agent_gateway.channel_manager.im_platforms.wecom import wecom_connect
from agent_gateway.channel_manager.im_platforms.wecom.wecom_connect import (
    WecomChannel,
    WecomConfig,
)
from agent_gateway.channel_manager.im_platforms.wecom.wecom_file_service import (
    WecomFileService,
)


# ---------------------------------------------------------------------------
# Test: WecomFileService
# ---------------------------------------------------------------------------

def test_wecom_file_service_init():
    """Test WecomFileService initialization."""
    ws_client = MagicMock()
    service = WecomFileService(
        ws_client=ws_client,
        max_download_size=10 * 1024 * 1024,
        download_timeout=30,
        workspace_dir="/tmp/test",
    )
    
    assert service.max_download_size == 10 * 1024 * 1024
    assert service.download_timeout == 30
    assert service.workspace_dir == "/tmp/test"


def test_get_media_type_for_file():
    """Test media type detection for files."""
    ws_client = MagicMock()
    service = WecomFileService(ws_client=ws_client)
    
    # 图片
    assert service.get_media_type_for_file("/path/to/image.jpg") == 'image'
    assert service.get_media_type_for_file("/path/to/image.png") == 'image'
    
    # 语音
    assert service.get_media_type_for_file("/path/to/audio.mp3") == 'voice'
    assert service.get_media_type_for_file("/path/to/audio.wav") == 'voice'
    
    # 视频
    assert service.get_media_type_for_file("/path/to/video.mp4") == 'video'
    assert service.get_media_type_for_file("/path/to/video.mov") == 'video'
    
    # 其他文件
    assert service.get_media_type_for_file("/path/to/document.pdf") == 'file'
    assert service.get_media_type_for_file("/path/to/document.docx") == 'file'


# ---------------------------------------------------------------------------
# Test: WecomConfig
# ---------------------------------------------------------------------------

def test_wecom_config_defaults():
    """Test WecomConfig default values."""
    config = WecomConfig()
    
    assert config.enabled is False
    assert config.bot_id == ""
    assert config.secret == ""
    assert config.max_download_size == 100 * 1024 * 1024
    assert config.download_timeout == 60
    assert config.send_file_allowed is True
    assert config.enable_file_download is True
    assert config.workspace_dir == ""


# ---------------------------------------------------------------------------
# Test: WecomChannel File Handling
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_wecom_channel_file_service_initialization():
    """Test that WecomChannel initializes file service."""
    config = WecomConfig(
        enabled=True,
        bot_id="test_bot_id",
        secret="test_secret",
        workspace_dir="/tmp/test_workspace",
    )
    router = MagicMock(spec=RobotMessageRouter)
    with patch('agent_gateway.channel_manager.im_platforms.wecom.wecom_connect.WECOM_AVAILABLE', True):
        with patch('agent_gateway.channel_manager.im_platforms.wecom.wecom_connect.WSClient'):
            channel = WecomChannel(config, router)
            
            # 验证文件服务相关属性已初始化
            assert hasattr(channel, '_file_service')
            assert hasattr(channel, '_sent_file_paths_by_req')


@pytest.mark.asyncio
@pytest.mark.parametrize("downloaded", [True, False], ids=["success", "failure"])
@pytest.mark.parametrize(
    "kind, prefix, success_content, failure_content",
    [
        ("image", "img", "[图片]", "[图片: 下载失败]"),
        ("file", "file", "[文件: report.pdf]", "[文件: report.pdf 下载失败]"),
        ("voice", "voice", "[语音]", "[语音: 下载失败]"),
        ("video", "video", "[视频]", "[视频: 下载失败]"),
    ],
)
async def test_wecom_media_download_uses_message_type(
    monkeypatch, kind, prefix, success_content, failure_content, downloaded
):
    monkeypatch.setattr(wecom_connect, "time", SimpleNamespace(time=lambda: 123.0))
    channel = WecomChannel(WecomConfig(), RobotMessageRouter())
    channel._file_service = MagicMock(spec=WecomFileService)
    attachment = {"path": "/ws/attachment"}
    channel._file_service.download_file.return_value = attachment if downloaded else None
    received = []
    channel.on_message(received.append)
    media = {"url": "url", "aeskey": "key", "filename": "report.pdf"}
    frame = {"body": {"chatid": "chat", kind: media}}

    await getattr(channel, f"_handle_{kind}_message")(frame)

    extra = {"filename": "report.pdf"} if kind == "file" else {}
    channel._file_service.download_file.assert_awaited_once_with(
        url="url", aes_key="key", message_id=f"{prefix}_123000", file_category=kind, **extra
    )
    content = success_content if downloaded else failure_content
    expected = {"content": content, "query": content}
    if downloaded:
        expected["files"] = [attachment]
    assert [msg.params for msg in received] == [expected]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, msgid, category, directory, local_name",
    [
        ("image", "", "image", "images", "img_120000_123000.bin"),
        ("image", "m1", "image", "images", "m1_123000.bin"),
        ("mixed", "m1", "image", "images", "m1_0_123000.bin"),
        ("file", "m1", "file", "files", "m1_123000_report_1.pdf"),
        ("voice", "m1", "voice", "voice", "m1_123000.bin"),
        ("video", "m1", "video", "video", "m1_123000.bin"),
    ],
)
async def test_wecom_media_category_and_persistence_directory(monkeypatch, kind, msgid, category, directory, local_name):
    # 区分通道生成的缺省 ID 和文件服务追加的落盘时间戳。
    monkeypatch.setattr(wecom_connect, "time", SimpleNamespace(time=lambda: 120.0))
    monkeypatch.setattr(
        "agent_gateway.channel_manager.im_platforms.wecom.wecom_file_service.time",
        SimpleNamespace(time=lambda: 123.0),
    )
    channel = WecomChannel(WecomConfig(), RobotMessageRouter())
    sdk = SimpleNamespace(download_file=AsyncMock(return_value={"buffer": b"data"}))
    channel._file_service = WecomFileService(sdk)
    persist = AsyncMock(return_value={"path": "/ws/saved", "file_category": directory})
    channel.set_file_persist_hook(persist)
    received = []
    channel.on_message(received.append)
    media = {"url": "url", "aeskey": "key"}
    if kind == "file":
        media["filename"] = "report:1.pdf"
    elif kind == "mixed":
        media = {"msgitem": [{"msgtype": "image", "image": media}]}
    frame = {"body": {"chatid": "chat", "msgid": msgid, kind: media}}

    await getattr(channel, f"_handle_{kind}_message")(frame)

    persist.assert_awaited_once_with(b"data", directory, local_name)
    [message] = received
    assert message.id == message.metadata["wecom_req_id"] == (msgid or "wecom_120000")
    [attachment] = message.params["files"]
    assert attachment["file_category"] == category
    assert attachment["name"] == ("report:1.pdf" if kind == "file" else local_name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fields, expected_name",
    [({}, "unknown_file"), ({"filename": ""}, ""), ({"filename": None}, None)],
)
async def test_wecom_file_download_failure_preserves_filename(fields, expected_name):
    channel = WecomChannel(WecomConfig(), RobotMessageRouter())
    channel._file_service = MagicMock(spec=WecomFileService)
    channel._file_service.download_file.return_value = None
    received = []
    channel.on_message(received.append)
    frame = {"body": {"chatid": "chat", "msgid": "m1", "file": {"url": "url", "aeskey": "key", **fields}}}

    await channel._handle_file_message(frame)

    channel._file_service.download_file.assert_awaited_once_with(
        url="url", aes_key="key", message_id="m1", file_category="file", filename=expected_name
    )
    content = f"[文件: {expected_name} 下载失败]"
    assert [msg.params for msg in received] == [{"content": content, "query": content}]


@pytest.mark.asyncio
async def test_wecom_media_persist_error_replies_without_dispatch():
    channel = WecomChannel(WecomConfig(), RobotMessageRouter())
    channel._file_service = MagicMock(spec=WecomFileService)
    channel._file_service.download_file.side_effect = AttachmentPersistError("unavailable")
    channel._send_attachment_error_reply = AsyncMock()
    received = []
    channel.on_message(received.append)
    frame = {"body": {"chatid": "chat", "image": {"url": "url", "aeskey": "key"}}}

    await channel._handle_image_message(frame)

    channel._send_attachment_error_reply.assert_awaited_once_with(frame)
    assert received == []


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
