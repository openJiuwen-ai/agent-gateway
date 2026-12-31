# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""WecomFileService - 企业微信文件服务

提供企业微信文件的下载和上传功能。
"""

from __future__ import annotations

import asyncio
import os
import stat
import time
from collections.abc import Callable
from typing import Any

from loguru import logger

from agent_gateway.channel_manager.im_platforms.attachment import AttachmentFileService
from agent_gateway.channel_manager.im_platforms.errors import (
    AttachmentPersistError,
    persist_downloaded_attachment,
)
from agent_gateway.channel_manager.im_platforms.file_types import (
    detect_file_extension,
    get_mime_type,
    safe_local_filename,
)

# 只有图片和普通文件的落盘目录与消息中的媒体类型不同。
_PERSIST_DIRECTORIES = {"image": "images", "file": "files"}

# WSClient.upload_media (wecom-aibot-sdk 1.0.8) accepts at most 100 chunks of 512 KiB.
_MAX_UPLOAD_BYTES = 100 * 512 * 1024


def _read_upload_file(file_path: str) -> bytes:
    """Keep the file in the worker, including when the awaiting task is cancelled."""
    before = os.stat(file_path)
    if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_UPLOAD_BYTES:
        raise ValueError("Invalid or oversized WeCom upload source")

    def opener(path: str, flags: int) -> int:
        # A FIFO substituted after stat must not block the worker on open.
        return os.open(path, flags | getattr(os, "O_NONBLOCK", 0))

    with open(file_path, "rb", opener=opener) as stream:
        opened = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(opened.st_mode)
            or not os.path.samestat(before, opened)
            or opened.st_size != before.st_size
        ):
            raise ValueError("WeCom upload source changed while opening")
        content = stream.read(before.st_size + 1)
    if len(content) != before.st_size:
        raise ValueError("WeCom upload source changed while reading")
    return content


class WecomFileService(AttachmentFileService):
    """企业微信文件服务，处理文件下载和上传。"""

    def __init__(
        self,
        ws_client: Any,
        max_download_size: int = 100 * 1024 * 1024,
        download_timeout: int = 60,
        workspace_dir: str = "",
    ):
        """初始化文件服务。

        Args:
            ws_client: 企业微信 WebSocket 客户端（WSClient 实例）
            max_download_size: 最大下载文件大小（字节）
            download_timeout: 下载超时时间（秒）
            workspace_dir: 工作空间目录
        """
        super().__init__()
        self._ws_client = ws_client
        self.max_download_size = max_download_size
        self.download_timeout = download_timeout
        self.workspace_dir = workspace_dir

    @staticmethod
    def _safe_filename(name: str) -> str:
        """生成安全的文件名。"""
        return safe_local_filename(name)

    async def download_file(
        self,
        url: str,
        aes_key: str,
        message_id: str,
        file_category: str = "file",
        filename: str | None = None,
    ) -> dict | None:
        """下载文件并交给目标 AgentServer 保存。

        Args:
            url: 文件下载地址
            aes_key: AES 解密密钥（Base64 编码）
            message_id: 消息 ID（用于生成文件名）
            file_category: 文件类别（image/file/voice/video）
            filename: 原始文件名（可选）

        Returns:
            文件信息字典，失败返回 None
        """
        try:
            # 使用 SDK 的 download_file 方法（自动处理 AES 解密）
            async with self._download_semaphore:
                result = await asyncio.wait_for(
                    self._ws_client.download_file(url, aes_key),
                    timeout=self.download_timeout,
                )

            if not result or "buffer" not in result:
                logger.error("[WecomFileService] 下载文件失败：无返回数据")
                return None

            file_data = result["buffer"]
            original_filename = result.get("filename") or filename

            # 检查文件大小
            if len(file_data) > self.max_download_size:
                logger.warning(
                    f"[WecomFileService] 文件过大: {len(file_data)} > {self.max_download_size}"
                )
                return None

            # 检查空文件
            if len(file_data) == 0:
                logger.warning("[WecomFileService] 下载的文件为空")
                return None

            # 检测文件扩展名
            extension = detect_file_extension(file_data)
            if not extension and original_filename:
                # 从原始文件名提取扩展名
                _, ext = os.path.splitext(original_filename)
                if ext:
                    extension = ext

            # 生成文件名
            timestamp = int(time.time() * 1000)
            if not extension:
                extension = ".bin"
            
            if file_category == "file" and original_filename:
                # 普通文件保留原始文件名
                safe_name = self._safe_filename(original_filename)
                local_filename = f"{message_id}_{timestamp}_{safe_name}"
            else:
                # 图片/语音/视频使用时间戳命名
                local_filename = f"{message_id}_{timestamp}{extension}"

            persist_category = _PERSIST_DIRECTORIES.get(file_category, file_category)
            persisted = await persist_downloaded_attachment(
                self._persist_hook, file_data, persist_category, local_filename,
            )
            file_info = {
                "path": persisted["path"],
                "name": original_filename or local_filename,
                "size": len(file_data),
                "mime_type": get_mime_type(extension),
                "file_category": file_category,
            }

            logger.info(
                f"[WecomFileService] 文件下载成功: {persist_category}/{local_filename} "
                f"size={len(file_data)}"
            )
            return file_info

        except asyncio.TimeoutError:
            logger.error(f"[WecomFileService] 下载文件超时: {url}")
            return None
        except AttachmentPersistError:
            raise
        except Exception as e:
            logger.error(f"[WecomFileService] 下载文件失败: {e}")
            return None

    async def upload_file(
        self,
        file_path: str,
        media_type: str,
        *,
        can_upload: Callable[[], bool] | None = None,
    ) -> str | None:
        """上传文件到企业微信。

        Args:
            file_path: 本地文件路径
            media_type: 媒体类型（file/image/voice/video）
            can_upload: 读取完成后在事件循环检查原通道是否仍允许上传

        Returns:
            media_id，失败返回 None
        """
        try:
            file_data = await asyncio.to_thread(_read_upload_file, file_path)
            if can_upload is not None and not can_upload():
                return None

            filename = os.path.basename(file_path)

            # 使用 SDK 的 upload_media 方法
            result = await self._ws_client.upload_media(
                file_data,
                type=media_type,
                filename=filename,
            )

            if not result or "media_id" not in result:
                logger.error("[WecomFileService] 上传文件失败：无 media_id 返回")
                return None

            media_id = result["media_id"]
            logger.info(
                f"[WecomFileService] 文件上传成功: {filename} -> {media_id}"
            )
            return media_id

        except Exception as e:
            logger.error(f"[WecomFileService] 上传文件失败: {e}")
            return None

    @classmethod
    def get_media_type_for_file(cls, file_path: str) -> str:
        """根据文件扩展名确定媒体类型。

        Args:
            file_path: 文件路径

        Returns:
            媒体类型（file/image/voice/video）
        """
        ext = os.path.splitext(file_path)[1].lower()
        
        # 图片
        if ext in {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp'}:
            return 'image'
        
        # 语音
        if ext in {'.mp3', '.wav', '.aac', '.ogg', '.flac', '.m4a'}:
            return 'voice'
        
        # 视频
        if ext in {'.mp4', '.mov', '.avi', '.mkv', '.flv', '.webm'}:
            return 'video'
        
        # 其他文件
        return 'file'
