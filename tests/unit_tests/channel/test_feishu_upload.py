# pylint: disable=protected-access
"""Tests for FeishuChannel media upload (P1)."""

import asyncio
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from unittest.mock import MagicMock, AsyncMock

import pytest
from e2a.message import Message, EventType

from agent_gateway.channel_manager.im_platforms.feishu import feishu_file_service
from agent_gateway.channel_manager.im_platforms.feishu.feishu_connect import FeishuChannel, FeishuConfig
from agent_gateway.channel_manager.base import RobotMessageRouter


def _make_channel() -> FeishuChannel:
    """Create a FeishuChannel with mocked dependencies."""
    config = FeishuConfig(
        enabled=True,
        app_id="test_app_id",
        app_secret="test_app_secret",
        enable_file_upload=True,
    )
    router = MagicMock(spec=RobotMessageRouter)
    ch = FeishuChannel(config, router)
    ch._api_client = MagicMock()
    # Mock _file_service with async methods
    ch._file_service = MagicMock()
    ch._file_service.upload_image = AsyncMock()
    ch._file_service.upload_file_resource = AsyncMock()
    return ch


def _make_file_message(files: list[str], receive_id: str = "oc_test123") -> Message:
    """Create a chat.file Message."""
    return Message(
        id="req_001",
        type="event",
        channel_id="feishu",
        session_id="sess_001",
        params={},
        timestamp=1000.0,
        ok=True,
        payload={"event_type": "chat.file", "files": files},
        event_type=EventType.CHAT_FILE,
        metadata={"feishu_chat_id": receive_id},
    )


@pytest.fixture
def upload_channel(tmp_path):
    ch = _make_channel()
    ch._file_service = feishu_file_service.FeishuFileService(ch._api_client, ch.config, str(tmp_path))
    api = ch._api_client.im.v1
    api.image.create.return_value.success.return_value = False
    api.file.create.return_value.success.return_value = True
    api.file.create.return_value.data.file_key = "file_test"
    api.message.create.return_value.success.return_value = True
    return ch


async def test_send_uses_fallback_key_after_source_cleanup(upload_channel, tmp_path):
    path = tmp_path / "figure.png"
    path.write_bytes(b"picture")
    api = upload_channel._api_client.im.v1

    def cleanup_after_upload():
        path.unlink()
        return True

    api.file.create.return_value.success.side_effect = cleanup_after_upload
    await upload_channel.send(_make_file_message([str(path)]))

    api.image.create.assert_called_once()
    api.file.create.assert_called_once()
    upload = api.file.create.call_args.args[0].request_body
    assert (upload.file_type, upload.file_name) == ("stream", path.name)
    assert upload.file.closed and not path.exists()
    api.message.create.assert_called_once()
    message = api.message.create.call_args.args[0].request_body
    assert (message.receive_id, message.msg_type) == ("oc_test123", "file")
    assert json.loads(message.content) == {"file_key": "file_test"}


async def test_fallback_size_belongs_to_second_open(upload_channel, tmp_path):
    path = tmp_path / "figure.png"
    path.write_bytes(b"first")
    api = upload_channel._api_client.im.v1

    def reject_image():
        path.write_bytes(b"second")
        return False

    def accept_file():
        path.write_bytes(b"replacement")
        return True

    api.image.create.return_value.success.side_effect = reject_image
    api.file.create.return_value.success.side_effect = accept_file
    result = await upload_channel._file_service.upload_image(str(path))
    assert result == {
        "file_key": "file_test", "file_name": path.name, "file_size": len(b"second"), "file_type": "file",
    }


@pytest.mark.parametrize("image,limit_mb", [(True, 20), (False, 30)])
@pytest.mark.parametrize("extra", [0, 1])
async def test_upload_limit_applies_to_opened_file(upload_channel, tmp_path, monkeypatch, image, limit_mb, extra):
    path = tmp_path / ("figure.png" if image else "report.pdf")
    path.write_bytes(b"initial")
    size = limit_mb * 1024 * 1024 + extra
    api = upload_channel._api_client.im.v1
    api.image.create.return_value.success.return_value = True
    api.image.create.return_value.data.image_key = "img_test"

    def open_changed_file(name, mode):
        with path.open("wb") as output:
            output.truncate(size)
        return open(name, mode)

    monkeypatch.setattr(feishu_file_service, "open", open_changed_file, raising=False)
    service = upload_channel._file_service
    upload = service.upload_image if image else service.upload_file_resource
    result = await upload(str(path))

    assert path.stat().st_size == size
    if extra:
        assert result is None
        api.image.create.assert_not_called()
        api.file.create.assert_not_called()
    elif image:
        assert result == {"image_key": "img_test", "file_key": "img_test", "file_type": "image"}
        api.file.create.assert_not_called()
    else:
        assert result == {
            "file_key": "file_test", "file_name": path.name, "file_size": size,
            "file_type": "pdf", "file_category": "file",
        }


@pytest.mark.parametrize("extra", [0, 1])
async def test_image_fallback_rechecks_limit(upload_channel, tmp_path, extra):
    path = tmp_path / "figure.png"
    path.write_bytes(b"initial")
    api = upload_channel._api_client.im.v1
    size = 20 * 1024 * 1024 + extra

    def reject_image():
        with path.open("wb") as output:
            output.truncate(size)
        return False

    api.image.create.return_value.success.side_effect = reject_image
    await upload_channel.send(_make_file_message([str(path)]))
    api.image.create.assert_called_once()
    assert path.stat().st_size == size
    if extra:
        api.file.create.assert_not_called()
        api.message.create.assert_not_called()
    else:
        api.file.create.assert_called_once()
        api.message.create.assert_called_once()


@pytest.mark.parametrize("raises", [False, True])
async def test_failed_fallback_closes_file_without_sending(upload_channel, tmp_path, raises):
    path = tmp_path / "figure.png"
    path.write_bytes(b"picture")
    api = upload_channel._api_client.im.v1
    if raises:
        api.file.create.side_effect = OSError("upload interrupted")
    else:
        api.file.create.return_value.success.return_value = False

    await upload_channel.send(_make_file_message([str(path)]))
    assert api.image.create.call_args.args[0].request_body.image.closed
    assert api.file.create.call_args.args[0].request_body.file.closed
    api.message.create.assert_not_called()


async def test_cancelled_image_upload_closes_source_without_fallback(upload_channel, tmp_path, monkeypatch):
    path = tmp_path / "figure.png"
    path.write_bytes(b"picture")
    api = upload_channel._api_client.im.v1
    loop = asyncio.get_running_loop()
    entered, closed = asyncio.Event(), asyncio.Event()
    release = threading.Event()

    @contextmanager
    def tracked_open(name, mode):
        try:
            with open(name, mode) as stream:
                yield stream
        finally:
            loop.call_soon_threadsafe(closed.set)

    def reject_after_release(request):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return api.image.create.return_value

    monkeypatch.setattr(feishu_file_service, "open", tracked_open, raising=False)
    api.image.create.side_effect = reject_after_release
    task = asyncio.create_task(upload_channel.send(_make_file_message([str(path)])))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
    await asyncio.wait_for(closed.wait(), 2)
    assert api.image.create.call_args.args[0].request_body.image.closed
    api.file.create.assert_not_called()
    api.message.create.assert_not_called()


# ---------------------------------------------------------------------------
# _is_image_file
# ---------------------------------------------------------------------------

def test_is_image_jpg():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/photo.jpg") is True


def test_is_image_jpeg():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/photo.jpeg") is True


def test_is_image_png():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/screenshot.png") is True


def test_is_image_gif():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/anim.gif") is True


def test_is_image_bmp():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/img.bmp") is True


def test_pdf_not_image():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/doc.pdf") is False


def test_txt_not_image():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/notes.txt") is False


def test_is_image_case_insensitive():
    ch = _make_channel()
    assert ch._is_image_file("/path/to/PHOTO.JPG") is True


# ---------------------------------------------------------------------------
# _upload_image
# ---------------------------------------------------------------------------

def test_upload_image_success():
    ch = _make_channel()
    mock_response = MagicMock()
    mock_response.success.return_value = True
    mock_response.data = MagicMock()
    mock_response.data.image_key = "img_v2_test_key"
    ch._api_client.im.v1.image.create.return_value = mock_response

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(b"fake png data")
        tmp_path = f.name

    try:
        result = ch._upload_image(tmp_path)
        assert result == "img_v2_test_key"
        ch._api_client.im.v1.image.create.assert_called_once()
    finally:
        os.unlink(tmp_path)


def test_upload_image_failure():
    ch = _make_channel()
    mock_response = MagicMock()
    mock_response.success.return_value = False
    mock_response.code = 99999
    mock_response.msg = "upload failed"
    ch._api_client.im.v1.image.create.return_value = mock_response

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(b"fake png data")
        tmp_path = f.name

    try:
        result = ch._upload_image(tmp_path)
        assert result is None
    finally:
        os.unlink(tmp_path)


def test_upload_image_file_not_found():
    ch = _make_channel()
    result = ch._upload_image("/nonexistent/path/image.png")
    assert result is None


# ---------------------------------------------------------------------------
# _upload_file
# ---------------------------------------------------------------------------

def test_upload_file_success():
    ch = _make_channel()
    mock_response = MagicMock()
    mock_response.success.return_value = True
    mock_response.data = MagicMock()
    mock_response.data.file_key = "file_v2_test_key"
    ch._api_client.im.v1.file.create.return_value = mock_response

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(b"fake pdf data")
        tmp_path = f.name

    try:
        result = ch._upload_file(tmp_path)
        assert result == "file_v2_test_key"
    finally:
        os.unlink(tmp_path)


def test_upload_file_failure():
    ch = _make_channel()
    mock_response = MagicMock()
    mock_response.success.return_value = False
    mock_response.code = 99999
    mock_response.msg = "upload failed"
    ch._api_client.im.v1.file.create.return_value = mock_response

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(b"fake pdf data")
        tmp_path = f.name

    try:
        result = ch._upload_file(tmp_path)
        assert result is None
    finally:
        os.unlink(tmp_path)


def test_upload_file_file_not_found():
    ch = _make_channel()
    result = ch._upload_file("/nonexistent/path/doc.pdf")
    assert result is None


# ---------------------------------------------------------------------------
# send() with chat.file event
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_send_image_file():
    ch = _make_channel()

    # Mock upload_image to return image_key
    ch._file_service.upload_image.return_value = {
        "image_key": "img_v2_abc",
        "file_type": "image",
    }

    # Mock message creation
    send_resp = MagicMock()
    send_resp.success.return_value = True
    ch._api_client.im.v1.message.create.return_value = send_resp

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(b"fake png")
        tmp_path = f.name

    try:
        msg = _make_file_message([tmp_path])
        await ch.send(msg)

        # Verify upload_image was called
        ch._file_service.upload_image.assert_called_once()
        # Verify message.create was called
        ch._api_client.im.v1.message.create.assert_called_once()
    finally:
        os.unlink(tmp_path)


@pytest.mark.asyncio
async def test_send_generic_file():
    ch = _make_channel()

    # Mock upload_file_resource to return file_key
    ch._file_service.upload_file_resource.return_value = {
        "file_key": "file_v2_xyz",
        "file_type": "stream",
    }

    # Mock message creation
    send_resp = MagicMock()
    send_resp.success.return_value = True
    ch._api_client.im.v1.message.create.return_value = send_resp

    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(b"fake pdf")
        tmp_path = f.name

    try:
        msg = _make_file_message([tmp_path])
        await ch.send(msg)

        # Verify upload_file_resource was called
        ch._file_service.upload_file_resource.assert_called_once()
        # Verify message.create was called
        ch._api_client.im.v1.message.create.assert_called_once()
    finally:
        os.unlink(tmp_path)


@pytest.mark.asyncio
async def test_send_file_upload_failure_sends_text_fallback():
    ch = _make_channel()

    # Mock upload_image to return None (failure)
    ch._file_service.upload_image.return_value = None

    # Mock message creation for fallback
    send_resp = MagicMock()
    send_resp.success.return_value = True
    ch._api_client.im.v1.message.create.return_value = send_resp

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        f.write(b"fake png")
        tmp_path = f.name

    try:
        msg = _make_file_message([tmp_path])
        await ch.send(msg)

        # upload_image should have been called
        ch._file_service.upload_image.assert_called_once()
        # message.create should NOT be called since upload failed and no fallback
        ch._api_client.im.v1.message.create.assert_not_called()
    finally:
        os.unlink(tmp_path)
