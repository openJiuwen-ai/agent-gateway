# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared download state for IM attachment file services."""

from __future__ import annotations

import asyncio

from agent_gateway.channel_manager.im_platforms.errors import AttachmentPersistHook


class AttachmentFileService:
    """Keep the download limit and AgentServer hook local to each channel instance."""

    def __init__(self) -> None:
        self._download_semaphore = asyncio.Semaphore(3)
        self._persist_hook: AttachmentPersistHook | None = None

    def set_persist_hook(self, hook: AttachmentPersistHook | None) -> None:
        self._persist_hook = hook
