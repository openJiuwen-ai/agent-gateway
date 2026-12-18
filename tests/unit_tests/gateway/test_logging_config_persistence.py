# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""个人版 logging_config：真实 YAML 落盘与运行时重载通知契约。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_gateway.config.logging.access import (
    clear_logging_config_repository,
    get_logging_body_in_config,
    merge_logging_levels_in_config,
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


def _build_logging_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any],
) -> tuple[Path, FilePersistentBackend, list[dict[str, Any] | None]]:
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    registry = build_gateway_store_registry(persistent_root=tmp_path, config_file=path)
    backend = FilePersistentBackend(registry=registry)
    set_logging_config_repository(LoggingConfigRepository(backend, YamlSectionCodec()))
    applied: list[dict[str, Any] | None] = []
    monkeypatch.setattr(
        "agent_gateway.common.logging_setup.apply_logging_config_payload",
        applied.append,
    )
    return path, backend, applied


@pytest.fixture
def logging_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    return _build_logging_env(
        tmp_path,
        monkeypatch,
        {
            "logging": {"level": "INFO", "gateway": "WARNING"},
            "channels": {"web": {"enabled": True}},
            "memory": {"enabled": False},
        },
    )


def _read_document(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


async def test_merge_persists_filtered_levels_and_notifies_runtime_reload(logging_env):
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
    # YAML 段可能把级别放在目录分组里，运行时收到重载通知而不是局部字段。
    assert applied == [None]
    assert await get_logging_body_in_config() == document["logging"]


async def test_merge_creates_missing_logging_section(tmp_path, monkeypatch):
    path, _, applied = _build_logging_env(
        tmp_path,
        monkeypatch,
        {
            "channels": {"web": {"enabled": True}},
            "memory": {"enabled": False},
        },
    )

    await merge_logging_levels_in_config({"level": "DEBUG", "harness": "TRACE"})

    document = _read_document(path)
    assert document["logging"] == {"level": "DEBUG", "harness": "TRACE"}
    assert document["channels"] == {"web": {"enabled": True}}
    assert document["memory"] == {"enabled": False}
    assert applied == [None]
    assert await get_logging_body_in_config() == document["logging"]


@pytest.mark.parametrize("updates", ["DEBUG", ["level"], None, 1])
async def test_invalid_merge_updates_leave_file_and_runtime_untouched(logging_env, updates):
    path, _, applied = logging_env
    before = path.read_bytes()

    with pytest.raises(ValueError):
        await merge_logging_levels_in_config(updates)

    assert path.read_bytes() == before
    assert applied == []


async def _raise_unavailable(*args: Any, **kwargs: Any) -> Any:
    raise StorageUnavailableError("injected write failure")


async def test_persistence_failure_skips_runtime_notification(
    logging_env, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, backend, applied = logging_env
    monkeypatch.setattr(backend, "update", _raise_unavailable)
    before = path.read_bytes()

    with pytest.raises(StorageUnavailableError):
        await merge_logging_levels_in_config({"level": "DEBUG"})

    assert applied == []
    assert path.read_bytes() == before
