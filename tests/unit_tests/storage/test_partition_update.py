# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry


@pytest.fixture
def partition_store(tmp_path):
    registry = StoreRegistry()
    registry.register("rows", StoreLayout(file=FileLayout(
        path=str(tmp_path / "{region}" / "{scope}" / "records.json"),
        shape="list",
        key_fields=("id",),
    )))
    return FilePersistentBackend(registry=registry)


async def test_update_without_scope_finds_record_in_later_partition(partition_store, tmp_path):
    store = partition_store
    first = {"region": "west", "scope": "a", "id": "one"}
    target = {"region": "west", "scope": "z", "id": "two"}
    outside = {"region": "east", "scope": "a", "id": "two"}
    for row in (first, target, outside):
        await store.create("rows", row)
    untouched = tmp_path / "west" / "a" / "records.json"
    original = untouched.read_bytes()

    updated = await store.update("rows", {"region": "west", "id": "two"}, {"enabled": False})

    assert updated == {**target, "enabled": False}
    assert await store.get("rows", target) == updated
    assert await store.get("rows", outside) == outside
    assert untouched.read_bytes() == original


async def test_unscoped_update_does_not_create_missing_record(partition_store):
    store = partition_store
    row = {"region": "west", "scope": "a", "id": "present"}
    await store.create("rows", row)

    assert await store.update("rows", {"id": "absent"}, {"enabled": True}) is None
    assert await store.list("rows") == [row]
