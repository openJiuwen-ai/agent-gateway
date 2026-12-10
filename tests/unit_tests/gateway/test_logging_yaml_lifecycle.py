# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Persistence and runtime notification contracts of personal logging settings."""

from unittest.mock import Mock

import pytest
import yaml
from e2a.logging_config import LOG_CONFIG_OP_DELETE, LOG_CONFIG_OP_FIELD

from agent_gateway.config.logging import access
from agent_gateway.config.logging.repository import LoggingConfigRepository
from agent_gateway.config.section import YamlSectionCodec
from agent_gateway.storage import FilePersistentBackend
from agent_gateway.storage_assembly.layouts import build_gateway_store_registry


@pytest.fixture
def logging_config(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(
        "channels:\n  web:\n    enabled: true\nlogging:\n  level: INFO\n  preview_user_content: false\n",
        encoding="utf-8",
    )
    registry = build_gateway_store_registry(persistent_root=tmp_path, config_file=path)
    repo = LoggingConfigRepository(FilePersistentBackend(registry=registry), YamlSectionCodec())
    monkeypatch.setattr(access, "_repo", repo)
    notify = Mock()
    monkeypatch.setattr(access, "_apply_runtime_levels", notify)
    return path, notify


async def test_merge_applies_persisted_levels_and_preserves_existing_options(logging_config):
    path, notify = logging_config
    await access.merge_logging_levels_in_config({
        "level": "DEBUG", "harness": "WARNING", "preview_user_content": True, "unknown": "x"
    })
    expected = {"level": "DEBUG", "harness": "WARNING", "preview_user_content": False}
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {
        "channels": {"web": {"enabled": True}}, "logging": expected
    }
    assert await access.get_logging_body_in_config() == expected
    notify.assert_called_once_with(expected)


async def test_replace_discards_old_options_but_preserves_adjacent_sections(logging_config):
    path, notify = logging_config
    await access.replace_logging_in_config({"level": None, "harness": "ERROR"})
    expected = {"harness": "ERROR"}
    assert await access.get_logging_body_in_config() == expected
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {
        "channels": {"web": {"enabled": True}}, "logging": expected
    }
    notify.assert_called_once_with(expected)


async def test_delete_restores_runtime_defaults_and_section_can_be_recreated(logging_config):
    path, notify = logging_config
    assert await access.delete_logging_in_config()
    assert await access.get_logging_body_in_config() == {}
    notify.assert_called_once_with({LOG_CONFIG_OP_FIELD: LOG_CONFIG_OP_DELETE})
    await access.merge_logging_levels_in_config({"level": "ERROR"})
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {
        "channels": {"web": {"enabled": True}}, "logging": {"level": "ERROR"}
    }


@pytest.mark.parametrize("update", [access.replace_logging_in_config, access.merge_logging_levels_in_config])
async def test_invalid_payload_leaves_file_and_runtime_untouched(logging_config, update):
    path, notify = logging_config
    before = path.read_bytes()
    with pytest.raises(ValueError, match="object"):
        await update(["DEBUG"])
    assert path.read_bytes() == before
    notify.assert_not_called()


async def test_persistence_error_prevents_runtime_notification(logging_config, monkeypatch):
    from unittest.mock import AsyncMock

    path, notify = logging_config
    before = path.read_bytes()
    repo = access.get_logging_config_repository()
    monkeypatch.setattr(repo, "merge_levels", AsyncMock(side_effect=OSError("disk unavailable")))
    with pytest.raises(OSError, match="disk unavailable"):
        await access.merge_logging_levels_in_config({"level": "DEBUG"})
    assert path.read_bytes() == before
    notify.assert_not_called()
