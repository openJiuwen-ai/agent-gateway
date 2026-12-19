# Portions adapted from xiaoluolyg/god under Apache-2.0.
# Portions Copyright (c) 2007 Pallets
# Portions Copyright (c) 2026 GOD project authors
# Copyright (c) Huawei Technologies Co., Ltd. 2025. All rights reserved.

"""XiaoYi Media Utils - 媒体下载、处理和保存功能。
基于 TypeScript xiaoyi-media.ts 实现。
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import os
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp.helpers import is_ip_address
from aiohttp.resolver import ThreadedResolver
from yarl import URL

from agent_gateway.common.paths import get_xy_tmp_dir

if TYPE_CHECKING:
    from aiohttp.abc import ResolveResult

logger = logging.getLogger(__name__)

_TMP_MEDIA_PATH = get_xy_tmp_dir()


# ==================== Configuration ====================
@dataclass
class MediaDownloadOptions:
    """媒体下载选项."""
    max_bytes: int = 30_000_000  # 30MB default
    timeout_ms: int = 60_000  # 60 seconds default


# ==================== Data Classes ====================
@dataclass
class DownloadedMedia:
    """已下载的媒体文件."""
    path: str
    content_type: str
    placeholder: str
    file_name: str | None = None


@dataclass
class MediaFile:
    """待下载的媒体文件信息."""
    uri: str
    mime_type: str
    name: str


# ==================== MIME Type Detection ====================
def is_image_mime_type(mime_type: str | None) -> bool:
    """检查 MIME 类型是否为图片."""
    if not mime_type:
        return False

    lower = mime_type.lower()

    # 标准格式: image/jpeg, image/png 等
    if lower.startswith("image/"):
        return True

    # 处理非标准格式，如 "jpeg" 而非 "image/jpeg"
    if "/" in lower:
        subtype = lower.split("/")[1]
    else:
        subtype = lower

    image_subtypes = ["jpeg", "jpg", "png", "gif", "webp", "bmp", "svg+xml", "svg"]
    return subtype in image_subtypes


def is_pdf_mime_type(mime_type: str | None) -> bool:
    """检查 MIME 类型是否为 PDF."""
    return (mime_type or "").lower() == "application/pdf"


def is_text_mime_type(mime_type: str | None) -> bool:
    """检查 MIME 类型是否为文本类型."""
    if not mime_type:
        return False

    lower = mime_type.lower()
    text_mimes = [
        "text/",
        "application/json",
        "application/xml",
        "text/xml",
    ]

    return any(lower.startswith(mime.rstrip("/")) for mime in text_mimes)


def _infer_placeholder(mime_type: str) -> str:
    """根据 MIME 类型推断占位符文本。"""
    if mime_type.startswith("image/"):
        return "<media:image>"
    elif mime_type.startswith("video/"):
        return "<media:video>"
    elif mime_type.startswith("audio/"):
        return "<media:audio>"
    elif mime_type == "application/pdf":
        return "<media:document>"
    elif mime_type.startswith("text/"):
        return "<media:text>"
    else:
        return "<media:document>"


def _require_public_media_ip(address: str) -> None:
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast or ip.is_reserved:
        raise ValueError(f"Blocked non-public media URL IP: {ip}")


def _validate_media_url(url: str) -> URL:
    """Validate URL syntax and IP literals, which bypass the connector resolver."""
    parsed = URL((url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported media URL scheme: {parsed.scheme!r}")
    host = parsed.raw_host
    if not host:
        raise ValueError("Media URL must include a hostname")
    bare = host.lower().rstrip(".")
    if bare in {"localhost", "localhost.localdomain"} or bare.endswith(".localhost"):
        raise ValueError(f"Blocked non-public media URL host: {host!r}")
    if is_ip_address(bare):
        _require_public_media_ip(bare)
    return parsed


class _PublicMediaResolver(ThreadedResolver):
    """Return only checked DNS answers to the connector that will dial them."""

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> list[ResolveResult]:
        addresses = await super().resolve(host, port, family)
        if not addresses:
            raise OSError(f"No DNS records for media host {host!r}")
        for record in addresses:
            _require_public_media_ip(record["host"])
        return addresses


def _safe_media_file_path(base_dir: Path, file_name: str) -> tuple[Path, str]:
    """Resolve a sanitized single-segment filename strictly inside base_dir."""
    raw = (file_name or "").strip()
    if not raw or "\x00" in raw:
        raise ValueError("Invalid media file_name")
    if "/" in raw or "\\" in raw or raw in {".", ".."}:
        raise ValueError(f"Unsafe media file_name (path traversal rejected): {file_name!r}")
    base_resolved = base_dir.resolve()
    target = (base_resolved / raw).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"Media file_name escapes download directory: {file_name!r}") from exc
    if target == base_resolved:
        raise ValueError(f"Invalid media file_name: {file_name!r}")
    return target, raw


# ==================== HTTP Download ====================
async def _fetch_from_url(
    url: str,
    max_bytes: int,
    timeout_ms: int
) -> tuple[bytes, str]:
    """
    从 URL 下载内容。

    Returns:
        tuple[bytes, str]: (buffer, mime_type)
    """
    media_url = _validate_media_url(url)
    timeout = aiohttp.ClientTimeout(total=timeout_ms / 1000)

    try:
        connector = aiohttp.TCPConnector(resolver=_PublicMediaResolver())
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.get(
                media_url,
                timeout=timeout,
                allow_redirects=False,
                headers={"User-Agent": "XiaoYi-Channel/1.0"}
            ) as response:
                if 300 <= response.status < 400:
                    raise ValueError(f"Redirects are not allowed for media download (HTTP {response.status})")
                response.raise_for_status()

                # 检查 content-length header (如果可用)
                content_length = response.headers.get("content-length")
                if content_length:
                    size = int(content_length)
                    if size > max_bytes:
                        raise ValueError(f"File too large: {size} bytes (limit: {max_bytes})")

                chunks = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    chunks.extend(chunk)
                    if len(chunks) > max_bytes:
                        raise ValueError(f"File too large: >{max_bytes} bytes (limit: {max_bytes})")
                buffer = bytes(chunks)

                # 检测 MIME 类型
                content_type = response.headers.get("content-type", "application/octet-stream")
                mime_type = content_type.split(";")[0].strip() if ";" in content_type else content_type

                return buffer, mime_type

    except aiohttp.ClientResponseError as response:
        status = response.status
        reason = response.reason
        raise RuntimeError(f"HTTP {status}: {reason}") from response
    except asyncio.TimeoutError as error:
        raise RuntimeError(f"Download timeout after {timeout_ms}ms") from error 


# ==================== Media Download and Save ====================
async def download_and_save_media(
    url: str,
    mime_type: str,
    file_name: str,
    options: MediaDownloadOptions | None = None,
) -> DownloadedMedia:
    """
    下载并保存媒体文件到本地磁盘。

    Args:
        url: 文件 URL
        mime_type: MIME 类型
        file_name: 文件名
        options: 下载选项

    Returns:
        DownloadedMedia: 已下载的媒体信息
    """
    if options is None:
        options = MediaDownloadOptions()

    logger.info(f"[XiaoYi Media] Downloading: {file_name} ({mime_type}) from {url}")

    try:
        if not _TMP_MEDIA_PATH.exists():
            _TMP_MEDIA_PATH.mkdir(parents=True, exist_ok=True)
        file_path, safe_name = _safe_media_file_path(_TMP_MEDIA_PATH, file_name)

        buffer, detected_mime_type = await _fetch_from_url(url, options.max_bytes, options.timeout_ms)

        # 使用检测到的 MIME 类型（如果提供的类型是通用的）
        final_mime_type = detected_mime_type if mime_type == "application/octet-stream" else mime_type

        logger.info(f"[XiaoYi Media] Downloaded {len(buffer)} bytes, MIME: {final_mime_type}")

        # 这里简化：由于 Python 版本没有直接访问 runtime.channel.media.saveMediaBuffer 的方式，
        # 我们返回路径占位符，实际的保存由调用者处理
        placeholder = _infer_placeholder(final_mime_type)

        with open(file_path, "wb") as f:
            f.write(buffer)

        return DownloadedMedia(
            path=file_path,  # 实际项目中应该保存并返回本地路径
            content_type=final_mime_type,
            placeholder=placeholder,
            file_name=safe_name,
        )

    except ValueError as e:
        logger.error(f"[XiaoYi Media] Download failed: {e}")
        raise
    except RuntimeError as e:
        logger.error(f"[XiaoYi Media] Network error: {e}")
        raise
    except Exception as e:
        logger.error(f"[XiaoYi Media] Error: {e}")
        raise


async def download_and_save_media_list(
    files: list[MediaFile],
    options: MediaDownloadOptions | None = None
) -> list[DownloadedMedia]:
    """
    下载并保存多个媒体文件。

    Args:
        files: 待下载的文件列表
        options: 下载选项

    Returns:
        list[DownloadedMedia]: 已下载的媒体信息列表
    """
    if options is None:
        options = MediaDownloadOptions()

    results: list[DownloadedMedia] = []

    for file in files:
        try:
            downloaded = await download_and_save_media(
                file.uri,
                file.mime_type,
                file.name,
                options
            )
            results.append(downloaded)
        except Exception as e:
            logger.error(f"[XiaoYi Media] Failed to download {file.name}: {e}")
            # 继续处理其他文件

    return results


# ==================== Media Payload Building ====================
def build_xiaoyi_media_payload(media_list: list[DownloadedMedia]) -> dict[str, Any]:
    """
    构建入站消息的媒体载荷。

    Args:
        media_list: 已下载的媒体列表

    Returns:
        dict: 包含 MediaPath, MediaType, MediaPaths, MediaTypes 等字段的载荷
    """
    if not media_list:
        return {}

    files = [dict(path=str(media.path), type=media.content_type or "") for media in media_list]
    return files


# ==================== Image Extraction ====================
@dataclass
class InputImageContent:
    """用于 AI 处理的图片内容。"""
    type: str = "image"
    data: str = ""  # Base64 编码的图片数据
    mime_type: str = ""


@dataclass
class ImageLimits:
    """图片下载限制。"""
    max_bytes: int = 10_000_000  # 10MB default
    timeout_ms: int = 30_000  # 30 seconds default


async def extract_image_from_url(url: str, limits: ImageLimits | None = None) -> InputImageContent:
    """
    从 URL 提取图片并返回 Base64 编码数据。

    Args:
        url: 图片 URL
        limits: 下载限制

    Returns:
        InputImageContent: 包含 Base64 编码的图片内容
    """
    if limits is None:
        limits = ImageLimits()

    buffer, mime_type = await _fetch_from_url(url, limits.max_bytes, limits.timeout_ms)

    # 验证是否为图片 MIME 类型
    if not is_image_mime_type(mime_type):
        raise ValueError(f"Unsupported image type: {mime_type}")

    return InputImageContent(
        type="image",
        data=base64.b64encode(buffer).decode("utf-8"),
        mime_type=mime_type,
    )


async def extract_text_from_url(
    url: str,
    max_bytes: int = 5_000_000,
    timeout_ms: int = 30_000
) -> str:
    """
    从 URL 提取文本内容。

    Args:
        url: 文件 URL
        max_bytes: 最大字节数 (默认 5MB)
        timeout_ms: 超时时间 (默认 30 秒)

    Returns:
        str: 文本内容
    """
    buffer, mime_type = await _fetch_from_url(url, max_bytes, timeout_ms)

    text_mimes = [
        "text/plain",
        "text/markdown",
        "text/html",
        "text/csv",
        "application/json",
        "application/xml",
        "text/xml",
    ]

    is_text_file = False
    for tm in text_mimes:
        if mime_type.startswith(tm.rstrip("/")) or mime_type == tm.rstrip("/"):
            is_text_file = True
            break

    if not is_text_file:
        raise ValueError(f"Unsupported text type: {mime_type}")

    return buffer.decode("utf-8")
