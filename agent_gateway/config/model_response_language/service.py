# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""模型回复语言：用户行 → ``__default__`` → ``auto``。不把默认行固化成用户行，无缓存。"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from agent_gateway.storage.access import get_persistent_store

from .constants import (
    DEFAULT_USER_ID,
    MODEL_RESPONSE_LANGUAGE_STORE,
    normalize_model_response_language,
)

logger = logging.getLogger(__name__)


def _row_token(row: dict[str, Any] | None, user_id: str) -> str | None:
    if not row:
        return None
    raw = row.get("model_response_language")
    token = normalize_model_response_language(raw)
    if token is None:
        logger.warning(
            "[ModelResponseLanguage] illegal row treated as missing user_id=%s value=%r",
            user_id,
            raw,
        )
        return None
    return token


class ModelResponseLanguageService:
    async def get_effective(self, user_id: str | None) -> tuple[str, str]:
        """返回 ``(auto|zh|en, user|default|fallback)``。读失败回 ``auto`` / ``fallback``。"""
        try:
            uid = str(user_id or "").strip()
            if uid and uid != DEFAULT_USER_ID:
                token = _row_token(await self._db_get(uid), uid)
                if token is not None:
                    return token, "user"
            token = _row_token(await self._db_get(DEFAULT_USER_ID), DEFAULT_USER_ID)
            if token is not None:
                return token, "default"
        except Exception:  # noqa: BLE001
            logger.exception("[ModelResponseLanguage] resolve failed user_id=%s", user_id)
        return "auto", "fallback"

    async def upsert_user(self, user_id: str, language: str) -> str:
        uid = str(user_id or "").strip()
        if not uid:
            raise ValueError("user_id is required")
        if uid == DEFAULT_USER_ID:
            raise ValueError("user_id must not be __default__")
        token = normalize_model_response_language(language)
        if token is None:
            raise ValueError("model_response_language must be auto, zh or en")
        await self._db_upsert(uid, token)
        return token

    async def upsert_default(self, language: str) -> str:
        token = normalize_model_response_language(language)
        if token is None:
            raise ValueError("model_response_language must be auto, zh or en")
        await self._db_upsert(DEFAULT_USER_ID, token)
        return token

    async def _db_get(self, user_id: str) -> dict[str, Any] | None:
        store = get_persistent_store()
        if store is None:
            return None
        await store.ensure_ready()
        try:
            return await store.get(MODEL_RESPONSE_LANGUAGE_STORE, {"user_id": user_id})
        except Exception:  # noqa: BLE001
            logger.exception("[ModelResponseLanguage] db get failed user_id=%s", user_id)
            return None

    def _require_store(self):
        store = get_persistent_store()
        if store is None:
            raise RuntimeError("PersistentStore is not wired")
        return store

    async def _db_upsert(self, user_id: str, language: str) -> dict[str, Any]:
        store = self._require_store()
        await store.ensure_ready()
        key = {"user_id": user_id}
        now = datetime.now(timezone.utc)
        existing = await store.get(MODEL_RESPONSE_LANGUAGE_STORE, key)
        if existing is None:
            record = {
                "user_id": user_id,
                "model_response_language": language,
                "revision": 1,
                "created_at": now,
                "updated_at": now,
            }
            return await store.create(MODEL_RESPONSE_LANGUAGE_STORE, record)
        try:
            revision = int(existing.get("revision") or 0) + 1
        except (TypeError, ValueError):
            revision = 1
        updated = await store.update(
            MODEL_RESPONSE_LANGUAGE_STORE,
            key,
            {
                "model_response_language": language,
                "revision": revision,
                "updated_at": now,
            },
        )
        if updated is None:
            return await store.create(
                MODEL_RESPONSE_LANGUAGE_STORE,
                {
                    "user_id": user_id,
                    "model_response_language": language,
                    "revision": 1,
                    "created_at": now,
                    "updated_at": now,
                },
            )
        return updated


_service: ModelResponseLanguageService | None = None


def get_model_response_language_service() -> ModelResponseLanguageService:
    global _service
    if _service is None:
        _service = ModelResponseLanguageService()
    return _service
