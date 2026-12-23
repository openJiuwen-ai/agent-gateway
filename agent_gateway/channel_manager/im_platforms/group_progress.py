# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared group progress hint scheduling for IM channels."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable


class GroupProgressTracker:
    """Schedule one short "still working" hint per slow group request.

    The channel keeps the platform specifics: whether a hint applies
    (``should_send``), which text to use (``build_hint_text``) and how to
    deliver it (``send_hint``). The tracker keeps the per-request state: the
    pending delay task and the already-sent marker, so a request can be
    cancelled, deduplicated and marked at most once.
    """

    def __init__(
        self,
        *,
        chat_id_key: str,
        task_name_prefix: str,
        log_tag: str,
        logger: logging.Logger,
        delay_seconds: float,
        should_send: Callable[[dict[str, Any]], bool],
        build_hint_text: Callable[[dict[str, Any]], str],
        send_hint: Callable[[str, str, str], Awaitable[bool]],
    ) -> None:
        self._chat_id_key = chat_id_key
        self._task_name_prefix = task_name_prefix
        self._log_tag = log_tag
        self._logger = logger
        self._delay_seconds = delay_seconds
        self._should_send = should_send
        self._build_hint_text = build_hint_text
        self._send_hint = send_hint
        self._pending_tasks: dict[str, asyncio.Task[None]] = {}
        self._sent_requests: set[str] = set()

    def clear(self, request_id: str) -> None:
        """Drop the pending hint task and the sent marker of one request."""
        pending_task = self._pending_tasks.pop(request_id, None)
        if pending_task and not pending_task.done():
            pending_task.cancel()
        self._sent_requests.discard(request_id)

    def should_schedule(self, request_id: str, metadata: dict[str, Any]) -> bool:
        """Whether a request still needs its delayed hint."""
        if not request_id:
            return False
        if request_id in self._pending_tasks:
            return False
        if request_id in self._sent_requests:
            return False
        return self._should_send(metadata)

    def schedule(self, request_id: str, metadata: dict[str, Any]) -> None:
        """Start the delayed hint task of a slow request."""
        if not self.should_schedule(request_id, metadata):
            return

        task = asyncio.create_task(
            self._send_after_delay(request_id, dict(metadata)),
            name=f"{self._task_name_prefix}-{request_id}",
        )
        self._pending_tasks[request_id] = task

    async def handle_processing_status(
        self, request_id: str, metadata: dict[str, Any], payload: dict[str, Any]
    ) -> None:
        """Follow a gateway ``processing_status`` event of one request."""
        if not request_id or not self._should_send(metadata):
            return

        if bool(payload.get("is_processing")):
            self.schedule(request_id, metadata)
            return

        self.clear(request_id)

    def cancel_all(self) -> None:
        """Cancel every pending hint task and forget all request state."""
        for task in list(self._pending_tasks.values()):
            if not task.done():
                task.cancel()
        self._pending_tasks.clear()
        self._sent_requests.clear()

    async def _send_after_delay(self, request_id: str, metadata: dict[str, Any]) -> None:
        """Send the hint when the request is still running after the delay."""
        try:
            await asyncio.sleep(self._delay_seconds)
            if self._pending_tasks.get(request_id) is not asyncio.current_task():
                return
            if request_id in self._sent_requests:
                return
            if not self._should_send(metadata):
                return

            group_chat_id = str(metadata.get(self._chat_id_key) or "").strip()
            hint_text = self._build_hint_text(metadata)
            if not group_chat_id or not hint_text:
                return

            if await self._send_hint(group_chat_id, hint_text, request_id):
                self._sent_requests.add(request_id)
                self._logger.info(
                    "%s 群进度提示已发送: request_id=%s chat_id=%s text=%s",
                    self._log_tag,
                    request_id,
                    group_chat_id,
                    hint_text,
                )
        except Exception as e:
            self._logger.warning("%s 群进度提示发送失败: %s", self._log_tag, e)
        finally:
            if self._pending_tasks.get(request_id) is asyncio.current_task():
                self._pending_tasks.pop(request_id, None)


__all__ = ["GroupProgressTracker"]
