# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""YAML mutations reuse only the document loaded under the current write lock."""

from contextlib import contextmanager

import pytest
from ruamel.yaml import YAML

from agent_gateway.storage import (
    DuplicateRecordError,
    FileLayout,
    FilePersistentBackend,
    StoreLayout,
    StoreRegistry,
)


@pytest.fixture
def channels(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(
        'profile: "personal"  # keep quotes\n'
        'channels:\n  web: {enabled: true}\n',
        encoding="utf-8",
    )
    registry = StoreRegistry()
    registry.register("channels", StoreLayout(file=FileLayout(
        path=str(path), format="yaml", yaml_pointer="/channels", key_fields=("id",),
    )))
    events = []

    @contextmanager
    def write_lock(timeout):
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    store = FilePersistentBackend(
        registry=registry, extra_write_locks={path: write_lock}, on_write=lambda target: events.append("notify"),
    )
    load = store._load_yaml_root

    def read(target):
        events.append("read")
        return load(target)

    monkeypatch.setattr(store, "_load_yaml_root", read)
    return store, path, events


async def test_each_mutation_reads_once_and_preserves_other_writers(channels):
    store, path, events = channels
    key = {"id": "new"}
    assert await store.create("channels", key) == key
    with path.open("a", encoding="utf-8") as handle:
        handle.write("logging: {level: DEBUG}\n")
    assert await store.update("channels", key, {"enabled": False}) == {**key, "enabled": False}
    assert await store.delete("channels", {"id": "web"}) is True

    text = path.read_text(encoding="utf-8")
    assert 'profile: "personal"' in text and "# keep quotes" in text
    assert YAML(typ="safe").load(text) == {
        "profile": "personal", "channels": {"new": {"enabled": False}}, "logging": {"level": "DEBUG"},
    }
    assert events == ["lock", "read", "notify", "unlock"] * 3


async def test_rejected_and_missing_mutations_do_not_publish(channels):
    store, path, events = channels
    before = path.read_bytes()
    with pytest.raises(DuplicateRecordError):
        await store.create("channels", {"id": "web"})
    assert await store.update("channels", {"id": "absent"}, {"enabled": True}) is None
    assert await store.delete("channels", {"id": "absent"}) is False
    assert path.read_bytes() == before
    assert events == ["lock", "read", "unlock"] * 3


async def test_delete_checks_the_locked_row_before_writing(channels):
    store, path, events = channels
    before = path.read_bytes()
    key = {"id": "web"}
    assert not await store.delete("channels", key, expected={**key, "enabled": False})
    assert path.read_bytes() == before
    assert events == ["lock", "read", "unlock"]
    events.clear()
    assert await store.delete("channels", key, expected={**key, "enabled": True})
    assert YAML(typ="safe").load(path.read_text(encoding="utf-8"))["channels"] == {}
    assert events == ["lock", "read", "notify", "unlock"]


async def test_partition_lookup_is_not_the_write_snapshot(tmp_path):
    registry = StoreRegistry()
    registry.register("channels", StoreLayout(file=FileLayout(
        path=str(tmp_path / "{scope}.yaml"), format="yaml", yaml_pointer="/channels", key_fields=("id",),
    )))
    path = tmp_path / "personal.yaml"
    path.write_text("channels: {web: {enabled: false}}\n", encoding="utf-8")

    @contextmanager
    def after_other_writer(timeout):
        # The partition was located before the previous writer released its lock.
        path.write_text(
            "channels: {web: {enabled: false, label: latest}}\nprofile: personal\n", encoding="utf-8",
        )
        yield

    store = FilePersistentBackend(registry=registry, extra_write_locks={path: after_other_writer})
    updated = await store.update("channels", {"id": "web"}, {"enabled": True})
    assert updated == {"id": "web", "enabled": True, "label": "latest"}
    assert YAML(typ="safe").load(path.read_text(encoding="utf-8")) == {
        "channels": {"web": {"enabled": True, "label": "latest"}}, "profile": "personal",
    }
