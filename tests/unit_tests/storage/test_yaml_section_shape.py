# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import pytest

from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry
from agent_gateway.storage.errors import StorageUnavailableError


def channel_store(path):
    registry = StoreRegistry()
    registry.register("channels", StoreLayout(file=FileLayout(
        path=str(path), format="yaml", yaml_pointer="/channels", key_fields=("id",),
    )))
    return FilePersistentBackend(registry=registry)


@pytest.mark.parametrize("section", ["[legacy, another]", "legacy"])
async def test_create_refuses_to_replace_incompatible_channel_section(tmp_path, section):
    path = tmp_path / "settings.yaml"
    path.write_text(f"channels: {section}\nprofile: personal\n", encoding="utf-8")
    original = path.read_bytes()
    store = channel_store(path)

    with pytest.raises(StorageUnavailableError, match="channels"):
        await store.create("channels", {"id": "new", "enabled": True})

    assert path.read_bytes() == original


@pytest.mark.parametrize("document", ["", "profile: personal\n", "channels: {}\n"])
async def test_create_initializes_missing_or_empty_channel_mapping(tmp_path, document):
    path = tmp_path / "settings.yaml"
    path.write_text(document, encoding="utf-8")
    store = channel_store(path)
    record = {"id": "new", "enabled": True}

    assert await store.create("channels", record) == record
    assert await channel_store(path).list("channels") == [record]
