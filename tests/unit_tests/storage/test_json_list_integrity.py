# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import json

import pytest

from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry
from agent_gateway.storage.errors import StorageUnavailableError


@pytest.mark.parametrize("wrapped", [False, True], ids=["array", "jobs-document"])
@pytest.mark.parametrize("operation", ["create", "update", "delete"])
async def test_mutation_preserves_json_array_with_invalid_entry(tmp_path, wrapped, operation):
    path = tmp_path / "jobs.json"
    rows = [{"id": "existing", "enabled": False}, "legacy-entry"]
    document = {"version": 1, "jobs": rows} if wrapped else rows
    path.write_text(json.dumps(document), encoding="utf-8")
    original = path.read_bytes()
    registry = StoreRegistry()
    registry.register("jobs", StoreLayout(file=FileLayout(
        path=str(path), key_fields=("id",), shape="list",
        json_document_key="jobs" if wrapped else "",
    )))
    store = FilePersistentBackend(registry=registry)
    with pytest.raises(StorageUnavailableError, match="index 1"):
        if operation == "create":
            await store.create("jobs", {"id": "new"})
        elif operation == "update":
            await store.update("jobs", {"id": "existing"}, {"enabled": True})
        else:
            await store.delete("jobs", {"id": "existing"})
    assert path.read_bytes() == original


async def test_repaired_legacy_array_can_be_updated_without_restarting_store(tmp_path, caplog):
    path = tmp_path / "jobs.json"
    registry = StoreRegistry()
    registry.register("jobs", StoreLayout(file=FileLayout(
        path=str(path), key_fields=("id",), shape="list", json_document_key="jobs",
    )))
    store = FilePersistentBackend(registry=registry)
    job = {"id": "old", "enabled": False}
    path.write_text(json.dumps([job, None]), encoding="utf-8")

    assert await store.get("jobs", {"id": "old"}) == job
    assert "index 1" in caplog.text

    path.write_text(json.dumps([job]), encoding="utf-8")
    assert await store.get("jobs", {"id": "old"}) == job
    updated = await store.update("jobs", {"id": "old"}, {"enabled": True})
    assert updated == {"id": "old", "enabled": True}
    assert json.loads(path.read_text(encoding="utf-8")) == {"version": 1, "jobs": [updated]}


@pytest.mark.parametrize("invalid_jobs", [{"old": {"enabled": True}}, "legacy", None])
async def test_create_preserves_document_with_non_array_jobs(tmp_path, invalid_jobs):
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps({"version": 1, "jobs": invalid_jobs}), encoding="utf-8")
    original = path.read_bytes()
    registry = StoreRegistry()
    registry.register("jobs", StoreLayout(file=FileLayout(
        path=str(path), key_fields=("id",), shape="list", json_document_key="jobs",
    )))
    store = FilePersistentBackend(registry=registry)

    with pytest.raises(StorageUnavailableError, match="expected JSON array for field 'jobs'"):
        await store.create("jobs", {"id": "new"})

    assert path.read_bytes() == original


async def test_empty_jobs_array_accepts_first_record(tmp_path):
    path = tmp_path / "schedule.json"
    path.write_text('{"version": 1, "scheduled": []}', encoding="utf-8")
    registry = StoreRegistry()
    registry.register("jobs", StoreLayout(file=FileLayout(
        path=str(path), key_fields=("id",), shape="list", json_document_key="scheduled",
    )))
    store = FilePersistentBackend(registry=registry)

    await store.create("jobs", {"id": "first"})
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1, "scheduled": [{"id": "first"}],
    }
