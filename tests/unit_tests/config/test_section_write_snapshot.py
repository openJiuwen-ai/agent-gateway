# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Storage reads and row identity across section document writes."""

from unittest.mock import AsyncMock

import pytest

from agent_gateway.config.logging import LoggingConfigRepository, db_logging_codec
from agent_gateway.config.memory import DbBodySectionCodec, MemoryConfigRepository
from agent_gateway.config.permissions import PermissionsConfigRepository, YamlSectionCodec
from agent_gateway.config.section import SectionDocument
from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry
from agent_gateway.storage.protocols.persistent import PersistentStore
from agent_gateway.storage.revision import RevisionConflictError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("replace", [False, True], ids=["merge", "replace"])
async def test_logging_write_uses_one_read_for_body_id_and_revision(replace):
    store = AsyncMock(spec=PersistentStore)
    repo = LoggingConfigRepository(store, db_logging_codec())
    store.list.return_value = [
        {"id": 8, "revision": 5, "level": "INFO", "console_level": "WARNING"}
    ]
    store.update.return_value = {"level": "DEBUG", "revision": 6}

    if replace:
        await repo.replace({"level": "DEBUG"})
    else:
        await repo.merge_levels({"level": "DEBUG"})

    store.list.assert_awaited_once_with("logging_config", limit=1)
    name, key, updates = store.update.await_args.args
    assert (name, key) == ("logging_config", {"id": 8})
    assert updates["revision"].expected_revision == 5
    assert updates["level"] == "DEBUG"
    assert updates["console_level"] == (None if replace else "WARNING")
    store.create.assert_not_awaited()


@pytest.mark.parametrize(
    ("operation", "initially_missing"),
    [
        ("merge", False),
        ("merge", True),
        ("upsert_body", False),
        ("upsert_body", True),
        ("replace", False),
    ],
)
async def test_memory_write_uses_latest_document_after_row_change(
    operation, initially_missing
):
    store = AsyncMock(spec=PersistentStore)
    repo = MemoryConfigRepository(store, DbBodySectionCodec())
    original = {"id": 4, "revision": 1, "body": {"limit": 1}}
    replacement = {"id": 5, "revision": 7, "source": "remote", "body": {"limit": 3}}
    store.list.side_effect = [[] if initially_missing else [original], [replacement]]

    async def update(name, key, updates):
        if key == {"id": 5}:
            return {**key, **updates}
        return None

    store.update.side_effect = update

    if operation == "upsert_body":
        saved = await repo.upsert_body({"enabled": True}, source="manager-config")
        assert saved.body == {"enabled": True}
        assert saved.source == "manager-config"
    elif operation == "replace":
        saved = await repo.replace({"enabled": True})
        assert saved.body == {"enabled": True}
        assert saved.source == "remote"
    else:
        saved = await repo.merge({"enabled": True})
        assert saved.body == {"limit": 3, "enabled": True}
        assert saved.source == "remote"
    assert saved.revision == 8
    assert store.update.await_args.args[1] == {"id": 5}
    store.create.assert_not_awaited()


async def test_replace_does_not_insert_over_a_deleted_versioned_row():
    store = AsyncMock(spec=PersistentStore)
    repo = LoggingConfigRepository(store, db_logging_codec())
    store.list.return_value = [{"id": 3, "revision": 7, "level": "DEBUG"}]
    store.update.return_value = None

    with pytest.raises(RevisionConflictError):
        await repo.replace({"level": "ERROR"})
    store.update.assert_awaited_once()
    store.create.assert_not_awaited()


@pytest.mark.parametrize("overwrite", [False, True], ids=["mutate", "upsert_body"])
async def test_memory_document_writes_use_one_read_and_increment_revision(overwrite):
    store = AsyncMock(spec=PersistentStore)
    repo = MemoryConfigRepository(store, DbBodySectionCodec())
    store.list.return_value = [
        {"id": 4, "revision": 8, "source": "local", "body": {"limit": 1}}
    ]
    store.update.side_effect = lambda name, key, updates: {**key, **updates}

    if overwrite:
        saved = await repo.upsert_body({"limit": 2})
        assert saved.body == {"limit": 2}
        assert saved.source == "manager"
    else:
        saved = await repo.set_forbidden_enabled(True)
        assert saved.body == {"limit": 1, "forbidden_memory_definition": {"enabled": True}}
        assert saved.source == "local"
    assert saved.revision == 9
    store.list.assert_awaited_once_with("memory_config", limit=1)
    assert store.update.await_args.args[1] == {"id": 4}


async def test_yaml_replace_drops_old_fields_without_reloading_the_section():
    store = AsyncMock(spec=PersistentStore)
    repo = PermissionsConfigRepository(store, YamlSectionCodec())
    row = {"enabled": True, "obsolete": True}
    store.list.return_value = [row]
    store.create.side_effect = lambda name, record: record

    saved = await repo.replace({"enabled": False})

    assert saved.body == {"enabled": False}
    store.list.assert_awaited_once_with("permissions_config", limit=1)
    store.delete.assert_awaited_once_with(
        "permissions_config",
        row,
        expected=row,
    )
    store.create.assert_awaited_once_with("permissions_config", {"enabled": False})
    store.update.assert_not_awaited()


@pytest.mark.parametrize(
    ("repository", "section", "initial", "recreated", "body"),
    [
        (
            PermissionsConfigRepository,
            "permissions",
            {},
            {"enabled": True, "obsolete": True},
            {"enabled": False},
        ),
        (
            PermissionsConfigRepository,
            "permissions",
            {"enabled": True, "obsolete": True},
            {"enabled": True, "extra": True},
            {"enabled": False},
        ),
        (
            LoggingConfigRepository,
            "logging",
            {"level": "INFO", "obsolete": True},
            {"level": "INFO", "extra": True},
            {"level": "DEBUG"},
        ),
    ],
)
async def test_yaml_replace_after_concurrent_recreation(
    tmp_path,
    monkeypatch,
    repository,
    section,
    initial,
    recreated,
    body,
):
    registry = StoreRegistry()
    name = f"{section}_config"
    layout = FileLayout(path=str(tmp_path / "config.yaml"), format="yaml", yaml_pointer=f"/{section}")
    registry.register(name, StoreLayout(file=layout))
    store = FilePersistentBackend(registry=registry)
    writer = FilePersistentBackend(registry=registry)
    await writer.create(name, initial)
    original_list = store.list

    async def recreate_after_read(name, **kwargs):
        rows = await original_list(name, **kwargs)
        monkeypatch.setattr(store, "list", original_list)
        assert await writer.delete(name, initial, expected=initial)
        await writer.create(name, recreated)
        return rows

    monkeypatch.setattr(store, "list", recreate_after_read)
    saved = await repository(store, YamlSectionCodec()).replace(body)

    assert saved.body == body
    assert await writer.list(name) == [body]


async def test_direct_upsert_discovers_an_absent_row_once():
    store = AsyncMock(spec=PersistentStore)
    repo = LoggingConfigRepository(store, db_logging_codec())
    store.list.return_value = []
    store.create.side_effect = lambda name, record: record

    saved = await repo.upsert(SectionDocument({"level": "DEBUG"}))

    assert saved.body == {"level": "DEBUG"}
    store.list.assert_awaited_once_with("logging_config", limit=1)
    store.update.assert_not_awaited()


async def test_direct_upsert_can_create_after_unguarded_update_misses():
    store = AsyncMock(spec=PersistentStore)
    repo = MemoryConfigRepository(store, DbBodySectionCodec())
    store.list.return_value = [{"id": 4, "revision": 1}]
    store.update.return_value = None
    store.create.side_effect = lambda name, record: record
    document = SectionDocument({"limit": 3}, source="manager", revision=9)

    assert await repo.upsert(document) == document
    store.create.assert_awaited_once()
