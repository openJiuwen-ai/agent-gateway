# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The levels of the gateway's own logs.

The levels can be written in the gateway's own config-gateway.yaml and in the config.yaml it shares with
jiuwenswarm. A key the gateway's own file holds is not read from the shared file. agent_server and permissions
are written in the server section, and permissions.log has a level of its own when one is written for it.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

import agent_gateway.common.logging_setup as ls
import agent_gateway.common.openjiuwen_logging as oj_logging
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
    assert paths.get_gateway_logs_dir() == data_dir / "logs-elsewhere", "the location comes from the shared file"


def test_agent_server_is_also_read_from_the_server_section(data_dir) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  server:\n    agent_server: WARNING\n")

    assert ls._resolve_logging_levels(None).agent_server == logging.WARNING


def test_gateway_levels_take_priority_over_shared_server_section(data_dir) -> None:
    _write(_shared_file(data_dir), "  server:\n    agent_server: WARNING\n    permissions: ERROR\n")
    _write(_own_file(data_dir), "  agent_server: INFO\n  permissions: DEBUG\n")

    levels = ls._resolve_logging_levels(None)

    assert (levels.agent_server, levels.permissions) == (logging.INFO, logging.DEBUG)


def test_permissions_log_has_a_level_of_its_own_only_when_one_is_written(data_dir) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  server:\n    agent_server: WARNING\n")
    levels = ls._resolve_logging_levels(None)
    assert (levels.permissions, levels.permissions_own) == (logging.WARNING, False), "it follows agent_server"

    _write(_own_file(data_dir), "  level: INFO\n  server:\n    permissions: ERROR\n")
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

        _write(_own_file(data_dir), "  level: INFO\n  server:\n    permissions: WARNING\n")
        update_gateway_log_levels(agent_server="CRITICAL")
        assert [handler.level for handler in handlers] == [logging.CRITICAL, logging.WARNING]
    finally:
        for handler in handlers:
            root.removeHandler(handler)
            handler.close()
        root.setLevel(previous_level)


def test_permissions_log_takes_its_own_level_when_the_handlers_are_built(data_dir, monkeypatch, tmp_path) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  server:\n    permissions: DEBUG\n")
    root = logging.getLogger("gateway")
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", logging.INFO)
    for attribute in (ls._GATEWAY_LOGGING_CONFIGURED_ATTR, ls._EXPLICIT_LOG_DIRECTORY_ATTR, ls._CONFIGURED_LOG_DIRECTORY_ATTR):
        monkeypatch.delattr(root, attribute, raising=False)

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


def test_the_level_of_one_log_is_read_from_its_directory_section(data_dir) -> None:
    _write(_own_file(data_dir), "  level: INFO\n  runtime:\n    openjiuwen_runtime: ERROR\n")

    assert ls.configured_log_level("runtime", "openjiuwen_runtime") == logging.ERROR
    assert ls.configured_log_level("gateway", "gateway") == logging.INFO


def test_the_level_of_the_runtime_log_file_is_set_on_its_file_handler(tmp_path) -> None:
    log_file = tmp_path / "openjiuwen_runtime.log"
    handler = logging.FileHandler(log_file)
    logging.getLogger().addHandler(handler)
    try:
        oj_logging._set_runtime_file_level(log_file, logging.ERROR)

        assert handler.level == logging.ERROR
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()
