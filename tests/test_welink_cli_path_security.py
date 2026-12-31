# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests validating cli_path in WeLink login start binding."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

try:
    from agent_gateway.channel_manager.web import welink_bindings
except ModuleNotFoundError:
    _repo_root = Path(__file__).resolve().parents[1]
    for pkg in ("agent_gateway", "agent_gateway.channel_manager", "agent_gateway.channel_manager.web"):
        if pkg not in sys.modules:
            m = types.ModuleType(pkg)
            m.__path__ = []
            sys.modules[pkg] = m
    _base = types.ModuleType("agent_gateway.channel_manager.base")
    _base.ChannelType = types.SimpleNamespace(WELINK=types.SimpleNamespace(value="welink"))
    sys.modules["agent_gateway.channel_manager.base"] = _base
    _pb = types.ModuleType("agent_gateway.channel_manager.web.persistent_bindings")
    _pb.BindingError = Exception
    sys.modules["agent_gateway.channel_manager.web.persistent_bindings"] = _pb
    _cs = types.ModuleType("agent_gateway.channel_manager.web.channel_sync")
    _cs.schedule_channel_config = lambda *a, **kw: None
    sys.modules["agent_gateway.channel_manager.web.channel_sync"] = _cs

    _spec = importlib.util.spec_from_file_location(
        "welink_bindings_under_test",
        _repo_root / "agent_gateway" / "channel_manager" / "web" / "welink_bindings.py",
    )
    assert _spec and _spec.loader
    welink_bindings = importlib.util.module_from_spec(_spec)
    sys.modules[_spec.name] = welink_bindings
    _spec.loader.exec_module(welink_bindings)


@pytest.mark.parametrize(
    "bad_cli",
    [
        "/bin/sh",
        "/usr/bin/python3",
        r"C:\Windows\System32\cmd.exe",
        "powershell.exe",
        "/usr/local/bin/../bin/welink-cli",
        "welink-cli;id",
        "welink-cli\x00.exe",
    ],
)
def test_validate_welink_cli_path_rejects_arbitrary_executables(bad_cli: str) -> None:
    with pytest.raises(ValueError):
        welink_bindings._validate_welink_cli_path(bad_cli)


@pytest.mark.parametrize(
    "good_cli",
    [
        None,
        "",
        "welink-cli",
        "welink-cli.exe",
        "/usr/local/bin/welink-cli",
        r"C:\Tools\welink-cli.exe",
    ],
)
def test_validate_welink_cli_path_allows_welink_cli(good_cli) -> None:
    res = welink_bindings._validate_welink_cli_path(good_cli)
    assert res.lower().endswith(("welink-cli", "welink-cli.exe"))
