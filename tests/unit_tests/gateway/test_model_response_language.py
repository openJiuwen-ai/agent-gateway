# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""模型回复语言：用户行优先，不把集群默认固化成用户行。"""

from __future__ import annotations

from typing import Any

import pytest

from agent_gateway.config.model_response_language.constants import DEFAULT_USER_ID
from agent_gateway.config.model_response_language.service import ModelResponseLanguageService


class _FakeStore:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def ensure_ready(self) -> None:
        return None

    async def get(self, name: str, key: dict[str, Any]) -> dict[str, Any] | None:
        assert name == "model_response_language_preference"
        return self.rows.get(str(key.get("user_id") or ""))

    async def create(self, name: str, record: dict[str, Any]) -> dict[str, Any]:
        uid = str(record["user_id"])
        self.rows[uid] = dict(record)
        return dict(record)

    async def update(
        self, name: str, key: dict[str, Any], updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        uid = str(key.get("user_id") or "")
        current = self.rows.get(uid)
        if current is None:
            return None
        current.update(updates)
        return dict(current)


@pytest.mark.asyncio
async def test_effective_does_not_copy_default_into_user_row(monkeypatch):
    store = _FakeStore()
    store.rows[DEFAULT_USER_ID] = {
        "user_id": DEFAULT_USER_ID,
        "model_response_language": "zh",
        "revision": 1,
    }
    monkeypatch.setattr(
        "agent_gateway.config.model_response_language.service.get_persistent_store",
        lambda: store,
    )
    svc = ModelResponseLanguageService()
    assert await svc.get_effective("u1") == "zh"
    assert "u1" not in store.rows

    store.rows["u1"] = {
        "user_id": "u1",
        "model_response_language": "en",
        "revision": 1,
    }
    assert await svc.get_effective("u1") == "en"


@pytest.mark.asyncio
async def test_illegal_user_row_falls_through_to_default(monkeypatch):
    store = _FakeStore()
    store.rows["u1"] = {"user_id": "u1", "model_response_language": "fr", "revision": 1}
    store.rows[DEFAULT_USER_ID] = {
        "user_id": DEFAULT_USER_ID,
        "model_response_language": "en",
        "revision": 1,
    }
    monkeypatch.setattr(
        "agent_gateway.config.model_response_language.service.get_persistent_store",
        lambda: store,
    )
    svc = ModelResponseLanguageService()
    assert await svc.get_effective("u1") == "en"
    assert store.rows["u1"]["model_response_language"] == "fr"


@pytest.mark.asyncio
async def test_missing_rows_fall_back_to_auto(monkeypatch):
    store = _FakeStore()
    monkeypatch.setattr(
        "agent_gateway.config.model_response_language.service.get_persistent_store",
        lambda: store,
    )
    svc = ModelResponseLanguageService()
    assert await svc.get_effective("u1") == "auto"
    assert store.rows == {}


@pytest.mark.asyncio
async def test_default_user_id_reads_default_row(monkeypatch):
    store = _FakeStore()
    store.rows[DEFAULT_USER_ID] = {
        "user_id": DEFAULT_USER_ID,
        "model_response_language": "zh",
        "revision": 1,
    }
    monkeypatch.setattr(
        "agent_gateway.config.model_response_language.service.get_persistent_store",
        lambda: store,
    )
    svc = ModelResponseLanguageService()
    assert await svc.get_effective(DEFAULT_USER_ID) == "zh"
    assert await svc.get_effective("") == "zh"
    assert await svc.get_effective(None) == "zh"
