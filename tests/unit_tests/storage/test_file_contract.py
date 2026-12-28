# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Contracts shared by file layouts and compatibility with on-disk data."""

import asyncio
import json

import pytest
from ruamel.yaml import YAML

from agent_gateway.storage import (
    DuplicateRecordError,
    FileLayout,
    FilePersistentBackend,
    StorageUnavailableError,
    StoreLayout,
    StoreRegistry,
)


def backend(layout):
    registry = StoreRegistry()
    registry.register("records", StoreLayout(file=layout))
    return FilePersistentBackend(registry=registry)


@pytest.fixture(params=["json-map", "json-list", "json-wrapped", "yaml-map"])
def file_store(request, tmp_path):
    kind = request.param
    file_format = "yaml" if kind == "yaml-map" else "json"
    layout = FileLayout(
        path=str(tmp_path / f"records.{file_format}"),
        format=file_format,
        shape="map" if kind.endswith("map") else "list",
        key_fields=("id",),
        yaml_pointer="/records" if file_format == "yaml" else "",
        json_document_key="records" if kind == "json-wrapped" else "",
    )
    return backend(layout), layout


async def test_reopened_store_preserves_shallow_update(file_store):
    store, layout = file_store
    key = {"id": "alpha"}
    await store.create("records", {
        **key, "owner": "team", "options": {"old": True}, "note": "before",
    })
    patched = await store.update("records", key, {"options": {"new": True}, "note": None})
    await store.close()

    expected = {**key, "owner": "team", "options": {"new": True}, "note": None}
    assert patched == expected
    assert await backend(layout).get("records", key) == expected


async def test_missing_primary_key_does_not_publish_or_modify_file(file_store):
    from pathlib import Path

    store, layout = file_store
    target = Path(layout.path)
    with pytest.raises(ValueError, match="id"):
        await store.create("records", {"value": "unaddressable"})
    assert not target.exists()

    first = {"id": "alpha", "value": "kept"}
    await store.create("records", first)
    saved = target.read_bytes()
    with pytest.raises(ValueError, match="id"):
        await store.create("records", {"value": "another"})
    assert target.read_bytes() == saved
    assert await backend(layout).list("records") == [first]


async def test_partial_composite_key_is_not_a_duplicate(tmp_path):
    layout = FileLayout(
        path=str(tmp_path / "records.json"),
        shape="list",
        key_fields=("service", "agent"),
    )
    store = backend(layout)
    first = {"service": "shared", "agent": "one"}
    second = {"service": "shared", "agent": "two"}
    await store.create("records", first)
    with pytest.raises(ValueError, match="agent") as error:
        await store.create("records", {"service": "shared"})
    assert not isinstance(error.value, DuplicateRecordError)
    await store.create("records", second)
    assert await backend(layout).list("records") == [first, second]

async def test_duplicate_and_missing_mutations_preserve_state(file_store):
    store, layout = file_store
    row = {"id": "alpha", "value": "original"}
    await store.create("records", row)

    with pytest.raises(DuplicateRecordError):
        await store.create("records", {"id": "alpha", "value": "replacement"})
    assert await store.update("records", {"id": "absent"}, {"value": "new"}) is None
    assert await store.delete("records", {"id": "absent"}) is False
    assert await backend(layout).list("records") == [row]

    assert await store.delete("records", {"id": "alpha"}) is True
    assert await backend(layout).get("records", {"id": "alpha"}) is None


async def test_delete_requires_the_expected_complete_snapshot(tmp_path):
    store = backend(FileLayout(path=str(tmp_path / "records.json")))
    original = {"value": "original"}
    await store.create("records", original)

    assert await store.delete("records", {}, expected={"value": "stale"}) is False
    assert await store.list("records") == [original]
    assert await store.delete("records", {}, expected=original) is True

    await store.create("records", {})
    await store.update("records", {}, {"value": "recreated"})
    assert await store.delete("records", {}, expected={}) is False
    assert await store.list("records") == [{"value": "recreated"}]


async def test_filter_sort_and_page_across_partitioned_files(tmp_path):
    layout = FileLayout(
        path=str(tmp_path / "{scope}" / "records.json"), key_fields=("id",), shape="list",
    )
    store = backend(layout)
    rows = [
        {"scope": "first", "id": "same", "enabled": True, "rank": 10},
        {"scope": "second", "id": "same", "enabled": True, "rank": 30},
        {"scope": "second", "id": "other", "enabled": False, "rank": 40},
    ]
    for row in rows:
        await store.create("records", row)

    assert await store.list(
        "records", filters={"enabled": True}, order_by="rank DESC", offset=1, limit=1,
    ) == [rows[0]]
    assert await store.delete("records", {"scope": "second", "id": "same"}) is True
    assert await store.get("records", {"scope": "first", "id": "same"}) == rows[0]


async def test_json_map_lookup_keeps_outer_key_and_other_filters(tmp_path):
    path = tmp_path / "records.json"
    path.write_text(json.dumps({"": None, "7": "legacy", "alpha": {"id": "old", "rank": 2}}), encoding="utf-8")
    store = backend(FileLayout(path=str(path), shape="map", key_fields=("id",)))

    assert await store.get("records", {"id": ""}) == {"id": "", "value": None}
    assert await store.get("records", {"id": "7"}) == {"id": "7", "value": "legacy"}
    assert await store.get("records", {"id": 7}) is None
    assert await store.get("records", {"id": "alpha", "rank": 3}) is None
    assert await store.get("records", {"id": "alpha"}) == {"id": "alpha", "rank": 2}
    assert await store.get("records", {"id": "old"}) is None


async def test_json_map_lookup_pages_across_mapping_and_legacy_array(tmp_path):
    store = backend(FileLayout(path=str(tmp_path / "{scope}.json"), shape="map", key_fields=("id",)))
    (tmp_path / "a.json").write_text('{"same": {"rank": 1}, "other": {"rank": 3}}', encoding="utf-8")
    (tmp_path / "b.json").write_text('[{"id": "same", "rank": 2}]', encoding="utf-8")

    assert await store.list(
        "records", filters={"id": "same"}, order_by="rank DESC", limit=1,
    ) == [{"id": "same", "rank": 2}]
    assert await store.list(
        "records", filters={"id": "same"}, order_by="rank DESC", offset=1,
    ) == [{"id": "same", "rank": 1}]

    (tmp_path / "c.json").write_text("{", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        await store.get("records", {"id": "same"})


async def test_json_map_path_field_does_not_filter_the_outer_key(tmp_path):
    store = backend(FileLayout(path=str(tmp_path / "{id}.json"), shape="map", key_fields=("id",)))
    (tmp_path / "a.json").write_text('{"other": {"rank": 1}}', encoding="utf-8")
    assert await store.get("records", {"id": "a"}) == {"id": "other", "rank": 1}


@pytest.mark.parametrize(("offset", "limit", "expected"), [
    (1, 2, [2, 3]),
    (2, None, [3, 4]),
    (0, 0, []),
    (-2, 1, [3]),
    (1, -1, [2, 3]),
])
async def test_partition_page_counts_only_matching_rows(tmp_path, offset, limit, expected):
    store = backend(FileLayout(path=str(tmp_path / "{scope}.json"), shape="list", key_fields=("id",)))
    for scope, ids in (("c", [3, 4]), ("b", [0]), ("a", [1, 0, 2])):
        rows = [{"id": i, "enabled": i != 0} for i in ids]
        (tmp_path / f"{scope}.json").write_text(json.dumps(rows), encoding="utf-8")

    page = await store.list("records", filters={"enabled": True}, offset=offset, limit=limit)
    assert [row["id"] for row in page] == expected


@pytest.mark.parametrize("operation", ["get", "update", "delete"])
async def test_partition_scan_checks_later_files_before_returning_or_writing(tmp_path, operation):
    store = backend(FileLayout(
        path=str(tmp_path / "{scope}.json"), shape="list", key_fields=("id",), json_document_key="jobs",
    ))
    first = tmp_path / "a.json"
    first.write_text('{"jobs": [{"id": "match"}]}', encoding="utf-8")
    original = first.read_bytes()
    (tmp_path / "b.json").write_text('{"jobs": {}}', encoding="utf-8")

    key = {"id": "match"}
    with pytest.raises(StorageUnavailableError, match="expected JSON array"):
        if operation == "get":
            await store.get("records", key)
        elif operation == "update":
            await store.update("records", key, {"enabled": False})
        else:
            await store.delete("records", key)
    assert first.read_bytes() == original


async def test_reads_legacy_wrapped_rows_and_writes_versioned_document(tmp_path):
    path = tmp_path / "jobs.json"
    path.write_text(
        json.dumps({"version": 1, "owner": "scheduler", "jobs": [{"id": "job", "enabled": True}]}),
        encoding="utf-8",
    )
    store = backend(FileLayout(
        path=str(path), shape="list", key_fields=("id",), json_document_key="jobs",
    ))
    assert await store.get("records", {"id": "job"}) == {"id": "job", "enabled": True}
    await store.update("records", {"id": "job"}, {"enabled": False})
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1, "jobs": [{"id": "job", "enabled": False}],
    }


async def test_yaml_scalar_edit_leaves_sibling_sections_intact(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("profile:\n  language: zh\n  enabled: true\nsibling: retained\n", encoding="utf-8")
    store = backend(FileLayout(
        path=str(path), format="yaml", yaml_pointer="/profile/language", yaml_scalar_field="value",
    ))
    assert await store.get("records", {}) == {"value": "zh"}
    await store.update("records", {}, {"value": "en"})
    assert YAML(typ="safe").load(path.read_text(encoding="utf-8")) == {
        "profile": {"language": "en", "enabled": True}, "sibling": "retained",
    }


async def test_concurrent_creates_from_separate_instances_keep_both_records(tmp_path):
    layout = FileLayout(path=str(tmp_path / "records.json"), key_fields=("id",))
    first, second = {"id": "first", "value": 1}, {"id": "second", "value": 2}
    await asyncio.gather(
        backend(layout).create("records", first),
        backend(layout).create("records", second),
    )
    assert await backend(layout).list("records", order_by="id") == [first, second]
