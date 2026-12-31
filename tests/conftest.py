# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Pytest configuration and shared fixtures for agent-gateway."""

from __future__ import annotations

import logging
from ipaddress import IPv4Address
from pathlib import Path
from socket import INADDR_LOOPBACK
from typing import Generator

import pytest


@pytest.fixture
def workspace_node_ips() -> dict[str, str]:
    loopback = IPv4Address(INADDR_LOOPBACK)
    return {"node_a": str(loopback), "node_b": str(loopback + 1)}


@pytest.fixture
def native_web_transport(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Exercise native Web behavior without starting or borrowing a process-wide host."""
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.config import GatewayExtensionConfig

    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "_LOCAL_CLI", None)
    monkeypatch.setattr(assembly, "load_gateway_config", lambda config=None: GatewayExtensionConfig(enabled=False))
    yield
    assert assembly.get_gateway_assembly() is None
    assert assembly._LOCAL_CLI is None


@pytest.fixture(autouse=True)
def _isolate_agent_gateway_logger(
    request: pytest.FixtureRequest,
) -> Generator[None, None, None]:
    """Keep package logger setup local to the test and let caplog see its records."""
    logger = logging.getLogger("agent_gateway")
    parent, level, propagate = logger.parent, logger.level, logger.propagate
    if "caplog" in request.fixturenames:
        if parent is not logging.root:
            logger.parent = logging.root
            logger.setLevel(level)
        logger.propagate = True
    try:
        yield
    finally:
        if logger.parent is not parent or logger.level != level:
            logger.parent = parent
            logger.setLevel(level)
        logger.propagate = propagate


@pytest.fixture(autouse=True)
def _isolate_gateway_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Keep data written by tests out of the real ``~/.jiuwenswarm``.

    The cache attributes are module-level in ``agent_gateway.common.paths``.
    Reset them before and after each test so a previous test cannot leak its
    temporary home into the next one.
    """
    import agent_gateway.common.paths as paths
    from agent_gateway.common import env_names

    # New names take precedence over the legacy ones below; drop any that leak
    # in from the developer shell so every test starts from the same baseline.
    for var in env_names.ALL:
        monkeypatch.delenv(var.name, raising=False)
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path / ".jiuwenswarm"))
    path_caches = (
        "_initialized",
        "_config_dir",
        "_workspace_dir",
        "_root_dir",
        "_workspace_base_dir",
        "_user_home",
    )
    for attr in path_caches:
        if hasattr(paths, attr):
            setattr(paths, attr, None)
    try:
        yield
    finally:
        for attr in path_caches:
            if hasattr(paths, attr):
                setattr(paths, attr, None)
