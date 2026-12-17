# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistence and message metadata for downloaded IM attachments."""

from __future__ import annotations

import asyncio
from typing import Any

from agent_gateway.channel_manager.im_platforms.errors import (
    AttachmentPersistHook,
    persist_downloaded_attachment,
)


class AttachmentFileService:
    """Keep the download limit and AgentServer hook local to each channel instance."""

    def __init__(self) -> None:
        self._download_semaphore = asyncio.Semaphore(3)
        self._persist_hook: AttachmentPersistHook | None = None

    def set_persist_hook(self, hook: AttachmentPersistHook | None) -> None:
        self._persist_hook = hook

    async def _persist_downloaded_file(
        self, content: bytes, category: str, filename: str,
    ) -> dict[str, Any]:
        """Persist through AgentServer; a missing or failed hook fails the message."""
        return await persist_downloaded_attachment(self._persist_hook, content, category, filename)


def attachment_file_info(
    persisted: dict[str, Any],
    *,
    content: bytes,
    filename: str,
    mime_type: str,
    file_category: str,
    display_name: str | None = None,
    file_key: str | None = None,
    download_code: str | None = None,
) -> dict[str, Any]:
    """Use the saved path, but derive size, MIME type and message category from the download.

    A channel may keep its own display name instead of the deduplicated storage name.
    """
    info: dict[str, Any] = {
        "path": persisted["path"],
        "name": display_name if display_name is not None else persisted.get("name", filename),
        "size": len(content),
        "mime_type": mime_type,
    }
    if file_key is not None:
        info["file_key"] = file_key
    if download_code is not None:
        info["download_code"] = download_code
    info["file_category"] = file_category
    return info
