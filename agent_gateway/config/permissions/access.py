# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""permissions_config 进程入口。"""

from __future__ import annotations

from typing import Any

from agent_gateway.config.permissions.repository import PermissionsConfigRepository
from agent_gateway.storage.async_bridge import schedule_awaitable

_repo: PermissionsConfigRepository | None = None


def set_permissions_config_repository(
    repo: PermissionsConfigRepository | None,
) -> None:
    global _repo
    _repo = repo


def get_permissions_config_repository() -> PermissionsConfigRepository | None:
    return _repo


def clear_permissions_config_repository() -> None:
    set_permissions_config_repository(None)


def schedule_permissions_config(awaitable: Any) -> None:
    schedule_awaitable(awaitable)


__all__ = [
    "clear_permissions_config_repository",
    "get_permissions_config_repository",
    "schedule_permissions_config",
    "set_permissions_config_repository",
]
