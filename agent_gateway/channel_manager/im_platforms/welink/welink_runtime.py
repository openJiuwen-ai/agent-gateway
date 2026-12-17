# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Own the shared WeLink reader; channel instances belong to the unified lifecycle."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from .welink_cli import WelinkCli
from .welink_reader import WelinkReader

logger = logging.getLogger("gateway")


@dataclass(frozen=True)
class WelinkReaderSettings:
    """Family-level shared reader configuration，不随单个 binding 变化。"""

    account: str
    credential_dir: str
    cli_path: str = "welink-cli"
    env: str = "pro"
    poll_interval_seconds: float = 4


class WelinkRuntime:
    """Keep only the shared reader and a stable channel view.

    Channel creation、注册和停止统一由公共生命周期负责；这里只向 reader 暴露
    一个由 `_runtimes` 派生、原地同步的只读视图，不拥有 Channel 实例真源。
    """

    def __init__(self) -> None:
        # 稳定映射对象：reader 整个生命周期持有同一引用，binding 变化只原地更新。
        self.channel_view: dict[str, Any] = {}
        self.reader: WelinkReader | None = None
        self.reader_task: asyncio.Task | None = None
        self.reader_settings: WelinkReaderSettings | None = None

    def replace_channels(self, channels: dict[str, Any]) -> None:
        """原地同步 live view，不换入另一个 dict。"""
        self.channel_view.clear()
        self.channel_view.update(channels)
        for channel in channels.values():
            channel._shared_binding_count = len(channels)

    async def reconcile_reader(self, settings: WelinkReaderSettings | None) -> None:
        """仅在 reader 设置变化或 0↔N 时重建，binding 局部变化不触发重建。"""
        if settings != self.reader_settings:
            await self.stop_reader()
            self.reader_settings = settings
        if settings is None or not self.channel_view:
            await self.stop_reader()
            return
        if self.reader_task is not None and not self.reader_task.done():
            return
        cli = WelinkCli(settings.cli_path, Path(settings.credential_dir), env_name=settings.env)
        self.reader = WelinkReader(
            cli, settings.account, settings.credential_dir,
            float(settings.poll_interval_seconds), self.channel_view,
        )
        self.reader_task = asyncio.create_task(self.reader.run(), name="welink-shared-reader")
        self.reader_task.add_done_callback(self._on_reader_done)

    def _on_reader_done(self, task: asyncio.Task) -> None:
        # done 回调可能晚于新 reader 创建（任务已结束但回调尚未调度）：
        # 只清理仍指向本次任务的引用，避免误清已被替换的新任务。
        if self.reader_task is task:
            self.reader_task = None
            self.reader = None
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning("[Welink] shared reader stopped with error: %s", exc)

    async def stop_reader(self) -> None:
        if self.reader_task is not None:
            self.reader_task.cancel()
            await asyncio.gather(self.reader_task, return_exceptions=True)
        self.reader_task = None
        self.reader = None

    async def stop(self) -> None:
        await self.stop_reader()
        self.channel_view.clear()


__all__ = ["WelinkReaderSettings", "WelinkRuntime"]
