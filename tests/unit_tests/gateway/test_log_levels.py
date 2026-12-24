# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The levels of the gateway's own logs.

The levels can be written in the gateway's own config-gateway.yaml and in the config.yaml it shares with
jiuwenswarm. A key the gateway's own file holds is not read from the shared file. agent_server and permissions
are written in the gateway section, and permissions.log has a level of its own when one is written for it.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

import agent_gateway.common.logging_setup as ls
import agent_gateway.common.paths as paths
from agent_gateway.common.logging_setup import update_gateway_log_levels


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A data directory of this test's own; the levels are read from its two configuration files."""
    monkeypatch.setattr(paths, "_workspace_base_dir", tmp_path)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    monkeypatch.setattr(ls, "get_config_file", lambda: tmp_path / "config" / "config-gateway.yaml")
    paths._forget_log_dirs()
    yield tmp_path
    paths._forget_log_dirs()


def _write(config: Path, logging_text: str) -> None:
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"logging:\n{logging_text}", encoding="utf-8")


def _own_file(data_dir) -> Path:
    return data_dir / "config" / "config-gateway.yaml"


def _shared_file(data_dir) -> Path:
    return data_dir / "config" / "config.yaml"


def test_gateway_rotation_uses_own_size_and_shared_retention(data_dir) -> None:
    _write(_shared_file(data_dir), "  max_bytes: 1024\n  backup_count: 3\n")
    _write(_own_file(data_dir), "  max_bytes: 512\n")

    assert ls._resolve_log_rotation(ls._load_logging_config_from_yaml()) == (512, 3)


def test_the_levels_are_read_from_the_shared_configuration_file(data_dir) -> None:
    _write(_shared_file(data_dir), "  level: WARNING\n")

    levels = ls._resolve_logging_levels(None)

    assert (levels.gateway, levels.channel, levels.agent_server) == (logging.WARNING,) * 3


def test_a_key_the_gateway_own_file_holds_is_not_read_from_the_shared_one(data_dir) -> None:
    _write(_shared_file(data_dir), "  level: WARNING\n  channel: ERROR\n")
    _write(_own_file(data_dir), "  level: INFO\n")

    levels = ls._resolve_logging_levels(None)

    assert levels.gateway == logging.INFO, "level is written in the gateway's own file"
    assert levels.channel == logging.ERROR, "channel is written in the shared file only"


def test_a_key_written_as_a_section_is_compared_inside_the_section(data_dir) -> None:
    _write(_shared_file(data_dir), "  gateway:\n    dir: logs-elsewhere\n    gateway: WARNING\n")
    _write(_own_file(data_dir), "  gateway:\n    gateway: ERROR\n")

    levels = ls._resolve_logging_levels(None)

    assert levels.gateway == logging.ERROR
    assert paths.get_gateway_logs_dir() == data_dir / "logs-elsewhere" / "gateway"


@pytest.mark.parametrize(
    ("gateway_levels", "expected"),
    [("", logging.ERROR), ("  gateway:\n    files:\n      channel.log: CRITICAL\n", logging.CRITICAL)],
)
def test_nested_channel_level_respects_config_precedence(data_dir, gateway_levels, expected) -> None:
    _write(_shared_file(data_dir), "  gateway:\n    files:\n      channel.log: WARNING\n")
    _write(_own_file(data_dir), "  channel:\n    channel: ERROR\n" + gateway_levels)

    assert ls._resolve_logging_levels(None).channel == expected


def test_gateway_files_ignore_server_levels(data_dir) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  server:\n    agent_server: WARNING\n    permissions: ERROR\n")

    levels = ls._resolve_logging_levels(None)
    assert (levels.agent_server, levels.permissions) == (logging.INFO,) * 2


def test_gateway_levels_take_priority_over_shared_server_section(data_dir) -> None:
    _write(_shared_file(data_dir), "  server:\n    agent_server: WARNING\n    permissions: ERROR\n")
    _write(_own_file(data_dir), "  agent_server: INFO\n  permissions: DEBUG\n")

    levels = ls._resolve_logging_levels(None)

    assert (levels.agent_server, levels.permissions) == (logging.INFO, logging.DEBUG)


def test_permissions_log_has_a_level_of_its_own_only_when_one_is_written(data_dir) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  gateway:\n    files:\n      agent_server.log: WARNING\n")
    levels = ls._resolve_logging_levels(None)
    assert (levels.permissions, levels.permissions_own) == (logging.WARNING, False), "it follows agent_server"

    _write(_own_file(data_dir), "  level: INFO\n  gateway:\n    files:\n      permissions.log: ERROR\n")
    levels = ls._resolve_logging_levels(None)
    assert (levels.agent_server, levels.permissions, levels.permissions_own) == (logging.INFO, logging.ERROR, True)


def test_permissions_log_follows_a_level_changed_at_runtime_unless_it_has_its_own(data_dir, tmp_path) -> None:
    _write(_own_file(data_dir), "  level: INFO\n")
    root = logging.getLogger("gateway")
    previous_level = root.level
    handlers = [logging.FileHandler(tmp_path / name) for name in ("agent_server.log", "permissions.log")]
    try:
        for handler in handlers:
            root.addHandler(handler)

        update_gateway_log_levels(agent_server="ERROR")
        assert [handler.level for handler in handlers] == [logging.ERROR, logging.ERROR]

        _write(_own_file(data_dir), "  level: INFO\n  gateway:\n    files:\n      permissions.log: WARNING\n")
        update_gateway_log_levels(agent_server="CRITICAL")
        assert [handler.level for handler in handlers] == [logging.CRITICAL, logging.WARNING]
    finally:
        for handler in handlers:
            root.removeHandler(handler)
            handler.close()
        root.setLevel(previous_level)


def test_permissions_log_takes_its_own_level_when_the_handlers_are_built(data_dir, monkeypatch, tmp_path) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  gateway:\n    files:\n      permissions.log: DEBUG\n")
    root = logging.getLogger("gateway")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", logging.INFO)
    monkeypatch.setattr(root, "propagate", True)
    monkeypatch.setattr(root, ls._GATEWAY_LOGGING_CONFIGURED_ATTR, False, raising=False)
    for attribute in (ls._EXPLICIT_LOG_DIRECTORY_ATTR, ls._CONFIGURED_LOG_DIRECTORY_ATTR):
        monkeypatch.setattr(root, attribute, None, raising=False)

    try:
        ls.setup_gateway_logger(log_directory=tmp_path)

        levels = {
            Path(handler.baseFilename).name: handler.level
            for handler in root.handlers
            if isinstance(handler, logging.FileHandler)
        }
        assert (levels["permissions.log"], levels["agent_server.log"]) == (logging.DEBUG, logging.INFO)
        assert root.isEnabledFor(logging.DEBUG)
    finally:
        for handler in list(root.handlers):
            handler.close()


def test_package_logging_reaches_caplog(caplog) -> None:
    logging.getLogger("agent_gateway.common.logging_setup").warning("package logging probe")

    assert "package logging probe" in caplog.messages


def test_the_level_of_one_log_is_read_from_its_directory_section(data_dir) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  gateway:\n    files:\n      runtime.log: ERROR\n")

    assert ls.configured_log_level("gateway", "runtime") == logging.ERROR
    assert ls.configured_log_level("gateway", "gateway") == logging.INFO


def test_gateway_service_level_and_file_overrides(data_dir) -> None:
    _write(
        _shared_file(data_dir),
        "  level: INFO\n  gateway:\n    level: WARNING\n    files:\n"
        "      runtime.log: DEBUG\n      full.log: ERROR\n",
    )
    _write(_own_file(data_dir), "  gateway:\n    files:\n      full: CRITICAL\n")

    section = ls._load_logging_config_from_yaml()
    levels = ls._resolve_logging_levels(None, section=section)
    assert (levels.gateway, levels.full, levels.console) == (logging.WARNING, logging.CRITICAL, logging.INFO)
    assert ls.configured_log_level("gateway", "runtime", section=section) == logging.DEBUG
