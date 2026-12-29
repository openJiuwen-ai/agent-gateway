# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Channel edits must be recomputed against the latest stored revision."""

from unittest.mock import AsyncMock

import pytest

from agent_gateway.config.channel import ChannelConfigRepository, DbRowChannelCodec
from agent_gateway.storage.protocols.persistent import PersistentStore
from agent_gateway.storage.revision import RevisionConflictError

pytestmark = pytest.mark.unit


def _row(revision, **body):
    return {
        "channel_id": "xiaoyi",
        "channel_name": f"name-{revision}",
        "channel_type": "im",
        "bot_id": f"bot-{revision}",
        "status": "paused",
        "revision": revision,
        "config": body,
    }


@pytest.mark.parametrize("operation", ["merge", "subsection", "binding", "app", "runtime"])
async def test_conflict_reapplies_edit_to_latest_body_and_metadata(operation):
    store = AsyncMock(spec=PersistentStore)
    repo = ChannelConfigRepository(store, DbRowChannelCodec())
    app = {"app_id": "a", "api_id": "api"}
    store.get.side_effect = [
        _row(1, options={"old": True}, apps=[dict(app)]),
        _row(2, options={"new": True}, apps=[{"app_id": "b"}, dict(app)]),
    ]
    expected = {"options": {"new": True}, "apps": [{"app_id": "b"}, dict(app)]}

    async def update(name, key, updates):
        if updates["revision"].expected_revision == 1:
            raise RevisionConflictError("concurrent edit")
        return {**key, **updates, "revision": 3}

    store.update.side_effect = update
    saved = None
    if operation == "merge":
        expected["enabled"] = True
        saved = await repo.merge_body("xiaoyi", {"enabled": True})
    elif operation == "subsection":
        expected["options"]["enabled"] = True
        saved = await repo.merge_or_replace_subsection("xiaoyi", "options", {"enabled": True})
    elif operation == "binding":
        expected["enabled"] = True
        body = await repo.edit_body("xiaoyi", lambda current: {**current, "enabled": True})
        assert body == expected
    elif operation == "app":
        expected["apps"][1]["enabled"] = True
        assert await repo.update_app_fields("xiaoyi", "a", {"enabled": True})
    else:
        expected["push_id"] = "p"
        expected["apps"][1]["push_id"] = "p"
        saved = await repo.update_xiaoyi_runtime({"push_id": "p"}, api_id="api")

    if operation in {"merge", "subsection", "runtime"}:
        assert saved is not None
        assert saved.revision == 3
        assert saved.body == expected
    assert store.get.await_count == store.update.await_count == 2
    name, key, updates = store.update.await_args.args
    assert (name, key) == ("channel_config", {"channel_id": "xiaoyi"})
    assert updates["revision"].expected_revision == 2
    assert updates["config"] == expected
    assert updates["channel_name"] == "name-2"
    assert updates["bot_id"] == "bot-2"
    assert updates["channel_type"] == "im"
    assert updates["status"] == "paused"
    store.create.assert_not_awaited()


async def test_app_removed_during_retry_is_not_recreated():
    store = AsyncMock(spec=PersistentStore)
    repo = ChannelConfigRepository(store, DbRowChannelCodec())
    store.get.side_effect = [_row(1, apps=[{"app_id": "a"}]), _row(2, apps=[])]
    store.update.side_effect = RevisionConflictError("app removed")

    assert not await repo.update_app_fields("xiaoyi", "a", {"enabled": True})
    assert store.get.await_count == 2
    store.update.assert_awaited_once()
    store.create.assert_not_awaited()


async def test_unchanged_binding_skips_write_but_matching_app_still_writes():
    store = AsyncMock(spec=PersistentStore)
    repo = ChannelConfigRepository(store, DbRowChannelCodec())
    apps = [{"app_id": "a", "enabled": True}]
    store.get.return_value = _row(1, apps=apps)
    store.update.return_value = _row(2, apps=apps)

    assert await repo.edit_body("xiaoyi", dict) == {"apps": apps}
    store.update.assert_not_awaited()
    assert await repo.update_app_fields("xiaoyi", "a", {"enabled": True})
    store.update.assert_awaited_once()
