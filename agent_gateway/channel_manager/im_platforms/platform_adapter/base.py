# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Shared state for concrete IM platform adapters."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from agent_gateway.channel_manager.im_platforms.platform_adapter.message import (
    MessageStore,
)
from agent_gateway.common.paths import logger
from agent_gateway.im_pipeline.im_inbound import IMHistoryMessage


class IMPlatformAdapterBase(ABC):
    """Own API client binding and the cached principal display name."""

    _history_user_id_field: str = "user_id"
    _reply_candidate_key: str = "reply_candidate_user_id"

    def __init__(self, *, api_client: Any = None) -> None:
        self._api_client = api_client
        self._message_store = MessageStore()
        self._target_user_name_cache: str | None = None

    def set_api_client(self, api_client: Any) -> None:
        self._api_client = api_client
        self._target_user_name_cache = None

    @abstractmethod
    def get_principal_user_id(self) -> str:
        """Return the configured principal user identifier."""

    @abstractmethod
    def resolve_user_display_name(self, user_id: str) -> str:
        """Resolve a display name for the supplied user identifier."""

    def get_principal_display_name(self) -> str:
        if self._target_user_name_cache is not None:
            return self._target_user_name_cache
        principal_user_id = self.get_principal_user_id()
        self._target_user_name_cache = (
            self.resolve_user_display_name(principal_user_id)
            if principal_user_id
            else ""
        )
        return self._target_user_name_cache

    def load_recent_messages(
        self,
        thread_id: str,
        limit: int = 500,
    ) -> list[IMHistoryMessage]:
        history = self._message_store.load_memory(thread_id)
        if not isinstance(history, list):
            return []

        recent_history = history[-limit:] if len(history) > limit else history
        user_id_field = self._history_user_id_field
        normalized_history: list[IMHistoryMessage] = []
        for item in recent_history:
            if not isinstance(item, dict):
                continue
            user_id = str(item.get(user_id_field) or "").strip()
            normalized_history.append(
                IMHistoryMessage(
                    user_id=user_id,
                    user_name=str(
                        item.get("user_name")
                        or self.resolve_user_display_name(user_id)
                    ).strip(),
                    content=str(item.get("content") or "").strip(),
                    timestamp_ms=int(item.get("timestamp") or 0),
                )
            )
        return normalized_history

    def build_relevance_metadata(
        self,
        metadata: dict[str, Any],
        *,
        sender_user_id: str,
        relevant: bool,
    ) -> dict[str, Any]:
        if not relevant:
            return {}

        if str(metadata.get("reply_scope") or "").strip():
            return {}
        if str(metadata.get("chat_type") or "").strip() != "group":
            return {}

        principal_user_id = self.get_principal_user_id()
        if not principal_user_id or sender_user_id == principal_user_id:
            return {}

        patch: dict[str, Any] = {
            self._reply_candidate_key: principal_user_id,
            "reply_candidate_reason": "processor_target_user",
            "reply_candidate_user_id": principal_user_id,
        }
        principal_name = self.get_principal_display_name()
        if principal_name:
            patch["reply_target_name"] = principal_name
        return patch

    @staticmethod
    def _lookup_interaction_user_id(name: str, *, log_tag: str) -> str:
        if not name:
            return ""
        try:
            from agent_gateway.common.paths import get_interactions_dir

            interactions_dir = get_interactions_dir()
            for fp in interactions_dir.glob("*.json"):
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if data.get("target_user_name") == name:
                        uid = str(data.get("target_user_id") or "").strip()
                        if uid:
                            return uid
                except Exception as exc:  # noqa: BLE001 - skip malformed interaction records
                    logger.debug("[%s] 解析交互文件 %s 失败: %s", log_tag, fp, exc)
                    continue
        except Exception as exc:  # noqa: BLE001 - interaction lookup is best-effort
            logger.warning("[%s] resolve_user_id_by_name 失败: %s", log_tag, exc)
        return ""
