# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Channel-specific edits against the personal edition's YAML document."""

import pytest
import yaml

from agent_gateway.config.channel import (
    CHANNEL_CONFIG_STORE_NAME,
    ChannelConfigRepository,
    YamlMapChannelCodec,
)
from agent_gateway.storage import FileLayout, FilePersistentBackend, StoreLayout, StoreRegistry


@pytest.fixture
def channel_file(tmp_path):
    path = tmp_path / "config.yaml"
    document = {
        "logging": {"level": "INFO"},
        "channels": {
            "web": {"enabled": True, "options": {"before": 1, "shared": "old"}},
            "feishu": {"enabled": False},
        },
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    registry = StoreRegistry()
    registry.register(
        CHANNEL_CONFIG_STORE_NAME,
        StoreLayout(file=FileLayout(
            path=str(path), format="yaml", shape="map", key_fields=("id",), yaml_pointer="/channels"
        )),
    )
    repo = ChannelConfigRepository(FilePersistentBackend(registry=registry), YamlMapChannelCodec())
    return repo, path


def read_web(path):
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert document["logging"] == {"level": "INFO"}
    assert document["channels"]["feishu"] == {"enabled": False}
    return document["channels"]["web"]


async def test_subsection_merge_then_replacement(channel_file):
    repo, path = channel_file
    await repo.merge_or_replace_subsection("web", "options", {"shared": "new", "after": 2})
    assert read_web(path) == {
        "enabled": True, "options": {"before": 1, "shared": "new", "after": 2}
    }
    await repo.merge_or_replace_subsection("web", "options", ["compact"])
    assert read_web(path) == {"enabled": True, "options": ["compact"]}

    await repo.merge_or_replace_subsection("web", "options", {"theme": "dark"})
    assert read_web(path) == {"enabled": True, "options": {"theme": "dark"}}


async def test_cleanup_removes_obsolete_yaml_keys(channel_file):
    repo, path = channel_file
    await repo.merge_body("web", {"legacy": True, "version": 1})
    result = await repo.replace_subsection_with_cleanup(
        "web", "options", {"theme": "light"}, {"enabled", "options"}
    )
    assert result.body == {"enabled": True, "options": {"theme": "light"}}
    assert read_web(path) == result.body
    assert (await repo.list_as_map())["web"] == result.body


async def test_cleanup_creates_missing_channel_with_whitelisted_fields(channel_file):
    repo, path = channel_file
    before = read_web(path)
    result = await repo.replace_subsection_with_cleanup(
        "new-channel", "apps", [{"app_id": "alpha"}], {"apps"}
    )
    assert result.channel_id == "new-channel"
    assert result.body == {"apps": [{"app_id": "alpha"}]}
    assert read_web(path) == before
    assert (await repo.get("new-channel")).body == result.body


async def test_update_one_app_preserves_siblings_and_channel_options(channel_file):
    repo, path = channel_file
    apps = [
        {"client_id": "first", "enabled": False, "name": "keep"},
        {"client_id": "second", "enabled": False},
    ]
    await repo.merge_body("web", {"apps": apps})
    assert await repo.update_app_fields(
        "web", "first", {"enabled": True}, app_id_key="client_id"
    )
    assert read_web(path) == {
        "enabled": True,
        "options": {"before": 1, "shared": "old"},
        "apps": [
            {"client_id": "first", "enabled": True, "name": "keep"},
            {"client_id": "second", "enabled": False},
        ],
    }


@pytest.mark.parametrize("channel, apps", [
    ("absent", None),
    ("web", {"app_id": "wrong-shape"}),
    ("web", [None, {"app_id": "other"}]),
])
async def test_missing_app_does_not_rewrite_file(channel_file, channel, apps):
    repo, path = channel_file
    if apps is not None:
        await repo.merge_body(channel, {"apps": apps})
    before = path.read_bytes()
    assert not await repo.update_app_fields(channel, "missing", {"enabled": True})
    assert path.read_bytes() == before
