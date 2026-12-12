# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from ruamel.yaml import YAML

from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry


async def test_yaml_mapping_key_remains_authoritative_after_update(tmp_path):
    path = tmp_path / "channels.yaml"
    path.write_text(
        "channels:\n"
        "  blue: {id: green, enabled: false}\n"
        "  green: {enabled: true}\n"
        "profile: personal\n",
        encoding="utf-8",
    )
    registry = StoreRegistry()
    registry.register("channels", StoreLayout(file=FileLayout(
        path=str(path), format="yaml", key_fields=("id",), yaml_pointer="/channels",
    )))
    store = FilePersistentBackend(registry=registry)

    assert await store.get("channels", {"id": "blue"}) == {"id": "blue", "enabled": False}
    await store.update("channels", {"id": "green"}, {"label": "edited"})

    saved = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    assert saved == {
        "channels": {
            "blue": {"enabled": False},
            "green": {"enabled": True, "label": "edited"},
        },
        "profile": "personal",
    }
