# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""用户习惯表读写：Gateway DB + 本机懒缓存；poll 仅点查缓存内用户。"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from agent_gateway.storage.access import get_persistent_store
from agent_gateway.storage.protocols.persistent import PersistentStore

from .cache import UserPreferenceCache, get_user_preference_cache
from .constants import (
    DEFAULT_USER_ID,
    USER_PREFERENCE_STORE,
    normalize_preferred_language,
)

logger = logging.getLogger(__name__)

_UNSET = object()


@dataclass(frozen=True, slots=True)
class _LanguageRead:
    language: str | None = None
    # 只有成功查到行不存在，才允许在同一存储上尝试创建。
    missing_from: PersistentStore | None = None


def _new_preference(
    user_id: str,
    language: str,
    now: datetime,
    extras: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "preferred_language": language,
        "revision": 1,
        "created_at": now,
        "updated_at": now,
        "extras": extras,
    }


def normalize_extras(raw: object) -> dict[str, Any] | None:
    """校验 extras：``None`` 或对象；禁止把 ``preferred_language`` 塞进 extras。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("extras must be a JSON object or null")
    if "preferred_language" in raw:
        raise ValueError("preferred_language must not be stored in extras")
    return dict(raw)


class UserPreferenceService:
    def __init__(self, cache: UserPreferenceCache | None = None) -> None:
        self._cache = cache or get_user_preference_cache()

    def _require_store(self):
        store = get_persistent_store()
        if store is None:
            raise RuntimeError("PersistentStore not wired")
        return store

    @staticmethod
    def _yaml_fallback_language() -> str:
        try:
            from agent_gateway.common.config import get_config

            lang = normalize_preferred_language(
                (get_config() or {}).get("preferred_language")
            )
            if lang:
                return lang
        except Exception:  # noqa: BLE001
            logger.debug("read yaml preferred_language failed", exc_info=True)
        return "en"

    async def _load_language(self, user_id: str) -> _LanguageRead:
        store = get_persistent_store()
        if store is None:
            return _LanguageRead()
        await store.ensure_ready()
        return await self._read_stored_language(store, user_id)

    async def _read_stored_language(
        self, store: PersistentStore, user_id: str
    ) -> _LanguageRead:
        try:
            row = await store.get(USER_PREFERENCE_STORE, {"user_id": user_id})
        except Exception:  # noqa: BLE001
            logger.exception("[UserPreference] db get failed user_id=%s", user_id)
            return _LanguageRead()
        if row is None:
            return _LanguageRead(missing_from=store)
        lang = normalize_preferred_language(row.get("preferred_language"))
        if lang:
            self._cache.put(user_id, lang, touch=True)
        return _LanguageRead(language=lang)

    async def get_language(self, user_id: str | None) -> str:
        """用户行 → ``__default__`` → yaml → ``en``；命中缓存会刷新 last_used_at。

        合法 ``user_id`` 且用户行不存在时，将当前解析结果 insert-if-absent
        固化为该用户配置，避免之后集群默认变更导致语言「飘」。
        写库失败不挡返回；下次查询会再尝试固化。
        """
        uid = str(user_id or "").strip()
        if not uid or uid == DEFAULT_USER_ID:
            return await self._default_language()

        cached = self._cache.get(uid, touch=True)
        if cached:
            return cached
        user = await self._load_language(uid)
        if user.language:
            return user.language
        resolved = await self._default_language()
        if user.missing_from is not None:
            await self._materialize_user_language(user.missing_from, uid, resolved)
        return resolved

    async def _default_language(self) -> str:
        cached = self._cache.get(DEFAULT_USER_ID, touch=True)
        if cached:
            return cached
        default = await self._load_language(DEFAULT_USER_ID)
        return default.language or self._yaml_fallback_language()

    async def _materialize_user_language(
        self, store: PersistentStore, user_id: str, language: str
    ) -> None:
        record = _new_preference(user_id, language, datetime.now(timezone.utc))
        try:
            await store.create(USER_PREFERENCE_STORE, record)
        except Exception:  # noqa: BLE001
            # user_id 唯一约束裁决并发创建；写入结果未知时也只缓存回读到的值。
            logger.info(
                "[UserPreference] insert-if-absent raced or failed user_id=%s",
                user_id,
                exc_info=True,
            )
            await self._read_stored_language(store, user_id)
        else:
            self._cache.put(user_id, language, touch=True)

    async def upsert_user_language(
        self,
        user_id: str,
        language: str,
        *,
        extras: Any = _UNSET,
    ) -> str:
        """用户写自己的偏好；禁止写 ``__default__``。"""
        uid = str(user_id or "").strip()
        if not uid:
            raise ValueError("user_id is required")
        if uid == DEFAULT_USER_ID:
            raise ValueError("user_id must not be __default__")
        lang = normalize_preferred_language(language)
        if lang is None:
            raise ValueError("preferred_language must be zh or en")
        await self._db_upsert(uid, lang, extras=extras)
        self._cache.put(uid, lang, touch=True)
        return lang

    async def upsert_default_language(
        self,
        language: str,
        *,
        extras: Any = _UNSET,
    ) -> str:
        """仅 Manager 路径写集群默认行。

        ``extras`` 未传时不覆盖库内已有 extras；显式传入（含 ``null``）才更新。
        """
        lang = normalize_preferred_language(language)
        if lang is None:
            raise ValueError("preferred_language must be zh or en")
        await self._db_upsert(DEFAULT_USER_ID, lang, extras=extras)
        self._cache.put(DEFAULT_USER_ID, lang, touch=True)
        return lang

    async def poll_refresh_cached(self) -> None:
        """先按使用 TTL 淘汰，再批量点查仍在缓存中的 user_id 刷新语言（不续命）。"""
        entries = self._cache.snapshot_for_refresh()
        if not entries:
            return
        store = get_persistent_store()
        if store is None:
            logger.debug("[UserPreference] poll skipped: PersistentStore not wired")
            return
        await store.ensure_ready()
        # 分片 IN：PersistentStore.list 仅等值 filters，逐条 get 更稳妥
        for user_id, entry in entries.items():
            try:
                row = await store.get(USER_PREFERENCE_STORE, {"user_id": user_id})
            except Exception:  # noqa: BLE001
                logger.exception(
                    "[UserPreference] poll get failed user_id=%s", user_id
                )
                continue
            self._cache.apply_refresh(user_id, entry, (row or {}).get("preferred_language"))

    async def _db_upsert(
        self,
        user_id: str,
        language: str,
        *,
        extras: Any = _UNSET,
    ) -> dict[str, Any]:
        store = self._require_store()
        await store.ensure_ready()
        key = {"user_id": user_id}
        now = datetime.now(timezone.utc)
        extras_provided = extras is not _UNSET
        extras_value = normalize_extras(extras) if extras_provided else None
        existing = await store.get(USER_PREFERENCE_STORE, key)
        if existing is None:
            record = _new_preference(user_id, language, now, extras_value)
            return await store.create(USER_PREFERENCE_STORE, record)
        updates: dict[str, Any] = {
            "preferred_language": language,
            "updated_at": now,
        }
        if extras_provided:
            updates["extras"] = extras_value
        try:
            rev = int(existing.get("revision") or 0)
            updates["revision"] = rev + 1
        except (TypeError, ValueError):
            updates["revision"] = 1
        updated = await store.update(USER_PREFERENCE_STORE, key, updates)
        if updated is None:
            # 并发删除后重试 create
            record = _new_preference(user_id, language, now, extras_value)
            return await store.create(USER_PREFERENCE_STORE, record)
        return updated


_service: UserPreferenceService | None = None


def get_user_preference_service() -> UserPreferenceService:
    global _service
    if _service is None:
        _service = UserPreferenceService()
    return _service


__all__ = (
    "UserPreferenceService",
    "get_user_preference_service",
    "normalize_extras",
)
