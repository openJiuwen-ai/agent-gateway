# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""logging_config 进程入口。"""

from __future__ import annotations

from typing import Any

from agent_gateway.config.logging.repository import (
    YAML_LOGGING_STORED_FIELDS,
    LoggingConfigRepository,
    merge_yaml_logging_levels,
)
from agent_gateway.storage.async_bridge import run_awaitable, schedule_awaitable

_repo: LoggingConfigRepository | None = None


def set_logging_config_repository(repo: LoggingConfigRepository | None) -> None:
    global _repo
    _repo = repo


def get_logging_config_repository() -> LoggingConfigRepository | None:
    return _repo


def clear_logging_config_repository() -> None:
    set_logging_config_repository(None)


def schedule_logging_config(awaitable: Any) -> None:
    schedule_awaitable(awaitable)


def _apply_runtime_levels(payload: dict[str, Any] | None) -> None:
    from agent_gateway.common.logging_setup import apply_logging_config_payload

    apply_logging_config_payload(payload)


def _legacy_persist_logging_levels(updates: dict[str, Any]) -> bool:
    from agent_gateway.common.config import update_config

    cleaned = {
        key: value
        for key, value in updates.items()
        if key in YAML_LOGGING_STORED_FIELDS and value is not None
    }
    if not cleaned:
        return False

    def _mutate(data: dict[str, Any]) -> dict[str, Any]:
        section = data.get("logging")
        if not isinstance(section, dict):
            section = {}
            data["logging"] = section
        merge_yaml_logging_levels(section, cleaned)
        return data

    update_config(_mutate)
    return True


async def get_logging_body_in_config() -> dict[str, Any]:
    repo = get_logging_config_repository()
    if repo is None:
        from agent_gateway.common.config import get_config

        raw = (get_config() or {}).get("logging")
        return dict(raw) if isinstance(raw, dict) else {}
    return await repo.get_body()


def get_logging_config_section_sync() -> dict[str, Any]:
    """同步读取 ``logging`` 段（Repository 注入时走 PersistentStore）。"""
    body = run_awaitable(get_logging_body_in_config())
    return dict(body) if isinstance(body, dict) else {}


async def merge_logging_levels_in_config(updates: dict[str, Any]) -> None:
    """合并 logging 级别字段并持久化，同时热更新本进程级别。"""
    if not isinstance(updates, dict):
        raise ValueError("logging updates must be an object")
    repo = get_logging_config_repository()
    if repo is None:
        if _legacy_persist_logging_levels(updates):
            _apply_runtime_levels(None)
        return

    document = await repo.merge_levels(updates)
    # The persisted YAML may group levels inside directory sections.
    _apply_runtime_levels(None if repo.stores_yaml else document.body)


__all__ = [
    "clear_logging_config_repository",
    "get_logging_body_in_config",
    "get_logging_config_repository",
    "get_logging_config_section_sync",
    "merge_logging_levels_in_config",
    "schedule_logging_config",
    "set_logging_config_repository",
]
