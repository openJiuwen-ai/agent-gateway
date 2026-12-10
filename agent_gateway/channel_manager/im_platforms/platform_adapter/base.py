# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.

"""Shared state for concrete IM platform adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from agent_gateway.channel_manager.im_platforms.platform_adapter.message import MessageStore


class IMPlatformAdapterBase(ABC):
    """Own API client binding and the cached principal display name."""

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
