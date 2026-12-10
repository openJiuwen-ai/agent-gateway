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
