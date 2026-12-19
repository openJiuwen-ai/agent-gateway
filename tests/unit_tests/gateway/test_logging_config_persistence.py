# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""个人版 logging_config：真实 YAML 落盘与运行时通知契约。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_gateway.config.logging.access import (
    clear_logging_config_repository,
    delete_logging_in_config,
    get_logging_body_in_config,
    merge_logging_levels_in_config,
    replace_logging_in_config,
    set_logging_config_repository,
)
from agent_gateway.config.logging.repository import LoggingConfigRepository
from agent_gateway.config.section import YamlSectionCodec
from agent_gateway.storage import FilePersistentBackend, StorageUnavailableError
from agent_gateway.storage_assembly.layouts import build_gateway_store_registry


@pytest.fixture(autouse=True)
def _clear_logging_repository():
    yield
    clear_logging_config_repository()


@pytest.fixture
def logging_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    path = tmp_path / "config.yaml"
    path.write_text(
        yaml.safe_dump({
            "logging": {"level": "INFO", "gateway": "WARNING"},
            "channels": {"web": {"enabled": True}},
            "memory": {"enabled": False},
        }),
        encoding="utf-8",
    )
    registry = build_gateway_store_registry(persistent_root=tmp_path, config_file=path)
    backend = FilePersistentBackend(registry=registry)
    set_logging_config_repository(LoggingConfigRepository(backend, YamlSectionCodec()))
    applied: list[dict[str, Any] | None] = []
    monkeypatch.setattr(
        "agent_gateway.common.logging_setup.apply_logging_config_payload",
        applied.append,
    )
    return path, backend, applied


def _read_document(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


async def test_merge_persists_filtered_levels_and_notifies_with_saved_body(logging_env):
    path, _, applied = logging_env

    await merge_logging_levels_in_config({
        "level": "DEBUG",
        "harness": "TRACE",
        "ignored_field": "TRACE",
        "console_level": None,
    })

    document = _read_document(path)
    assert document["logging"] == {
        "level": "DEBUG",
        "gateway": "WARNING",
        "harness": "TRACE",
    }
    assert document["channels"] == {"web": {"enabled": True}}
    assert document["memory"] == {"enabled": False}
    assert applied == [document["logging"]]
    assert await get_logging_body_in_config() == document["logging"]


async def test_replace_rewrites_section_and_notifies_with_new_body(logging_env):
    path, _, applied = logging_env

    await replace_logging_in_config({
        "level": "ERROR",
        "channel": "WARNING",
        "gateway": None,
        "preview_user_content": False,
    })

    document = _read_document(path)
    assert document["logging"] == {
        "level": "ERROR",
        "channel": "WARNING",
        "preview_user_content": False,
    }
    assert document["channels"] == {"web": {"enabled": True}}
    assert document["memory"] == {"enabled": False}
    assert applied == [document["logging"]]
    assert await get_logging_body_in_config() == document["logging"]


async def test_delete_removes_section_and_merge_recreates_it(logging_env):
    path, _, applied = logging_env

    assert await delete_logging_in_config() is True
    document = _read_document(path)
    assert "logging" not in document
    assert document["channels"] == {"web": {"enabled": True}}
    assert document["memory"] == {"enabled": False}
    assert applied == [{"op": "delete"}]

    await merge_logging_levels_in_config({"level": "WARNING"})
    document = _read_document(path)
    assert document["logging"] == {"level": "WARNING"}
    assert document["channels"] == {"web": {"enabled": True}}
    assert document["memory"] == {"enabled": False}
    assert applied == [{"op": "delete"}, {"level": "WARNING"}]


@pytest.mark.parametrize("updates", ["DEBUG", ["level"], None, 1])
async def test_invalid_merge_updates_leave_file_and_runtime_untouched(logging_env, updates):
    path, _, applied = logging_env
    before = path.read_bytes()

    with pytest.raises(ValueError):
        await merge_logging_levels_in_config(updates)

    assert path.read_bytes() == before
    assert applied == []


@pytest.mark.parametrize("body", ["DEBUG", ["level"], None])
async def test_invalid_replace_body_leaves_file_and_runtime_untouched(logging_env, body):
    path, _, applied = logging_env
    before = path.read_bytes()

    with pytest.raises(ValueError):
        await replace_logging_in_config(body)

    assert path.read_bytes() == before
    assert applied == []


async def _raise_unavailable(*args: Any, **kwargs: Any) -> Any:
    raise StorageUnavailableError("injected write failure")


@pytest.mark.parametrize(
    ("operation", "method"),
    [
        ("merge", "update"),
        ("replace", "delete"),
        ("delete", "delete"),
    ],
)
async def test_persistence_failure_skips_runtime_notification(
    logging_env, monkeypatch: pytest.MonkeyPatch, operation: str, method: str
) -> None:
    path, backend, applied = logging_env
    monkeypatch.setattr(backend, method, _raise_unavailable)
    before = path.read_bytes()

    with pytest.raises(StorageUnavailableError):
        if operation == "merge":
            await merge_logging_levels_in_config({"level": "DEBUG"})
        elif operation == "replace":
            await replace_logging_in_config({"level": "DEBUG"})
        else:
            await delete_logging_in_config()

    assert applied == []
    assert path.read_bytes() == before
