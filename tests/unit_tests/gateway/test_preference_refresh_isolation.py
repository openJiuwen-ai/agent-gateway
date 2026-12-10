# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.config.user_preference import service
from agent_gateway.config.user_preference.cache import UserPreferenceCache


@pytest.mark.asyncio
async def test_preference_poll_distinguishes_read_failure_from_deleted_row(monkeypatch):
    cache = UserPreferenceCache()
    for user in ("temporarily-offline", "updated", "deleted"):
        cache.put(user, "zh")

    unavailable = True
    reads = []

    async def lookup(table, key):
        user = key["user_id"]
        reads.append(user)
        if user == "temporarily-offline" and unavailable:
            raise OSError("read unavailable")
        if user == "deleted":
            return None
        return {"user_id": user, "preferred_language": "en"}

    store = SimpleNamespace(ensure_ready=AsyncMock(), get=lookup)
    monkeypatch.setattr(service, "get_persistent_store", lambda: store)
    preferences = service.UserPreferenceService(cache=cache)

    await preferences.poll_refresh_cached()
    assert cache.get("temporarily-offline", touch=False) == "zh"
    assert cache.get("updated", touch=False) == "en"
    assert cache.get("deleted", touch=False) is None

    reads.clear()
    unavailable = False
    await preferences.poll_refresh_cached()
    assert cache.get("temporarily-offline", touch=False) == "en"
    assert sorted(reads) == ["temporarily-offline", "updated"]
