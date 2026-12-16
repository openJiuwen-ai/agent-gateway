# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.storage import (
    DuplicateRecordError,
    FileLayout,
    FilePersistentBackend,
    StoreLayout,
    StoreRegistry,
)


@pytest.mark.parametrize(("fmt", "shape"), [("json", "map"), ("json", "list"), ("yaml", "map")])
async def test_renaming_to_existing_key_preserves_both_records(tmp_path, fmt, shape):
    path = tmp_path / f"records.{fmt}"
    registry = StoreRegistry()
    registry.register("rows", StoreLayout(file=FileLayout(
        path=str(path), format=fmt, shape=shape, key_fields=("id",),
    )))
    store = FilePersistentBackend(registry=registry)
    first = {"id": "one", "value": "original"}
    second = {"id": "two", "value": "occupied"}
    await store.create("rows", first)
    await store.create("rows", second)
    if shape == "map":
        await store.create("rows", {"id": "2"})
        with pytest.raises(DuplicateRecordError):
            await store.create("rows", {"id": 2})
        with pytest.raises(DuplicateRecordError):
            await store.update("rows", {"id": "one"}, {"id": 2})
        assert await store.get("rows", {"id": "2"}) == {"id": "2"}
    before = path.read_bytes()

    with pytest.raises(DuplicateRecordError):
        await store.update("rows", {"id": "one"}, {"id": "two"})

    assert path.read_bytes() == before
    reopened = FilePersistentBackend(registry=registry)
    assert await reopened.get("rows", {"id": "one"}) == first
    assert await reopened.get("rows", {"id": "two"}) == second

    renamed = await reopened.update("rows", {"id": "one"}, {"id": "free"})
    assert renamed == {"id": "free", "value": "original"}
    assert await store.get("rows", {"id": "one"}) is None
    assert await store.get("rows", {"id": "free"}) == renamed


@pytest.mark.parametrize("operation", ["create", "rename"])
async def test_yaml_list_rejects_colliding_mapping_keys(tmp_path, operation):
    path = tmp_path / "rows.yaml"
    registry = StoreRegistry()
    registry.register("rows", StoreLayout(file=FileLayout(
        path=str(path), format="yaml", shape="list", key_fields=("id",),
    )))
    store = FilePersistentBackend(registry=registry)
    await store.create("rows", {"id": "one", "value": "source"})
    await store.create("rows", {"id": "2", "value": "occupied"})
    before = path.read_bytes()

    with pytest.raises(DuplicateRecordError):
        if operation == "create":
            await store.create("rows", {"id": 2, "value": "new"})
        else:
            await store.update("rows", {"id": "one"}, {"id": 2})
    assert path.read_bytes() == before


async def test_composite_rename_checks_full_destination_identity(tmp_path):
    registry = StoreRegistry()
    registry.register("agents", StoreLayout(file=FileLayout(
        path=str(tmp_path / "agents.json"), shape="list", key_fields=("service", "agent"),
    )))
    store = FilePersistentBackend(registry=registry)
    source = {"service": "alpha", "agent": "one"}
    occupied = {"service": "beta", "agent": "one"}
    available = {"service": "alpha", "agent": "two"}
    neighbour = {"service": "beta", "agent": "two"}
    for key in (source, occupied, neighbour):
        await store.create("agents", key)

    with pytest.raises(DuplicateRecordError):
        await store.update("agents", source, {"service": "beta"})
    assert await store.update("agents", source, {"agent": "two"}) == available
    assert await store.get("agents", source) is None
    for key in (available, occupied, neighbour):
        assert await store.get("agents", key) == key
