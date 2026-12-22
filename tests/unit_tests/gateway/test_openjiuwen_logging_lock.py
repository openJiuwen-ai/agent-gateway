# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The openjiuwen logging of the Gateway: no log file of the SDK, and lock files in the run directory."""

from __future__ import annotations

import logging

import pytest

from agent_gateway.common import openjiuwen_logging, paths


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "get_user_workspace_dir", lambda: tmp_path)
    return tmp_path


def test_builtin_config_keeps_lock_files_in_the_run_directory(workspace, monkeypatch):
    captured: list[dict] = []
    monkeypatch.setattr(
        "openjiuwen.core.common.logging.log_config.configure_log_config",
        captured.append,
    )

    assert openjiuwen_logging.configure_openjiuwen_core_logging() is False

    (config,) = captured
    assert config["log_path"] == f"{workspace / 'logs' / 'gateway'}/"
    assert config["lock_path"] == f"{workspace / 'run'}/"
    assert config["output"] == ["console"]
    assert config["interface_output"] == [] and config["performance_output"] == []


def test_older_openjiuwen_that_rejects_the_lock_directory_is_still_configured(workspace, monkeypatch, caplog):
    calls: list[dict] = []

    def configure(config: dict) -> None:
        calls.append(config)
        if "lock_path" in config:
            raise RuntimeError("default backend config has unsupported keys: ['lock_path']")

    monkeypatch.setattr("openjiuwen.core.common.logging.log_config.configure_log_config", configure)

    assert openjiuwen_logging.configure_openjiuwen_core_logging() is False

    assert len(calls) == 2
    assert "lock_path" in calls[0] and "lock_path" not in calls[1]
    assert calls[1]["log_path"] == f"{workspace / 'logs' / 'gateway'}/"
    assert "bootstrap failed" not in caplog.text


def test_own_logs_of_the_sdk_get_no_file(workspace):
    """The Gateway writes no line through the SDK, so none of the SDK's loggers gets a file handler."""
    from openjiuwen.core.common.logging import LogManager

    try:
        openjiuwen_logging.configure_openjiuwen_core_logging()
        file_handlers = [
            handler
            for core_logger in LogManager.get_all_loggers().values()
            for handler in core_logger.logger().handlers
            if isinstance(handler, logging.FileHandler)
        ]
        assert file_handlers == []
        assert not (workspace / "logs" / "gateway" / "jiuwen.log").exists()
    finally:
        LogManager.reset()
