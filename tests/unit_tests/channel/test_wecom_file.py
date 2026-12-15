# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Tests for WecomChannel file functionality."""

from unittest.mock import MagicMock, patch

import pytest

from agent_gateway.channel_manager.base import RobotMessageRouter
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


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
