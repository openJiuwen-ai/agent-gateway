# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests preventing AppleScript injection in macOS directory/file pickers."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

try:
    from agent_gateway.channel_manager.web import dialog_capture, directory_picker
except ModuleNotFoundError:
    _repo_root = Path(__file__).resolve().parents[1]
    for pkg in ("agent_gateway", "agent_gateway.channel_manager", "agent_gateway.channel_manager.web"):
        if pkg not in sys.modules:
            sys.modules[pkg] = types.ModuleType(pkg)
    _dc_spec = importlib.util.spec_from_file_location(
        "agent_gateway.channel_manager.web.dialog_capture",
        _repo_root / "agent_gateway" / "channel_manager" / "web" / "dialog_capture.py",
    )
    assert _dc_spec and _dc_spec.loader
    dialog_capture = importlib.util.module_from_spec(_dc_spec)
    sys.modules[_dc_spec.name] = dialog_capture
    _dc_spec.loader.exec_module(dialog_capture)

    _dp_spec = importlib.util.spec_from_file_location(
        "agent_gateway.channel_manager.web.directory_picker",
        _repo_root / "agent_gateway" / "channel_manager" / "web" / "directory_picker.py",
    )
    assert _dp_spec and _dp_spec.loader
    directory_picker = importlib.util.module_from_spec(_dp_spec)
    sys.modules[_dp_spec.name] = directory_picker
    _dp_spec.loader.exec_module(directory_picker)


def test_select_file_macos_passes_title_and_dir_as_argv_not_script() -> None:
    payload = '" & (do shell script "id > /tmp/pwned") & "'
    evil_dir = '/tmp/dir" & (do shell script "whoami") & "'
    captured: list[list[str]] = []

    def fake_capture(argv, **kwargs):
        captured.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="/tmp/picked.bin\n", stderr="")

    with patch.object(dialog_capture.subprocess, "run", side_effect=fake_capture):
        res = directory_picker._select_file_macos(evil_dir, payload)

    assert res is not None
    assert len(captured) == 1
    cmd = captured[0]
    assert cmd[0] == "osascript"
    assert cmd[1] == "-e"
    script_src = cmd[2]
    assert payload not in script_src
    assert evil_dir not in script_src
    assert "do shell script" not in script_src
    assert cmd[3] == "--"
    assert cmd[4] == evil_dir
    assert cmd[5] == payload


def test_select_directory_macos_passes_dir_as_argv_not_script() -> None:
    evil_dir = '/tmp/" & (do shell script "touch /tmp/pwned") & "'
    captured: list[list[str]] = []

    def fake_capture(argv, **kwargs):
        captured.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="/tmp/picked_dir\n", stderr="")

    with patch.object(dialog_capture.subprocess, "run", side_effect=fake_capture):
        res = directory_picker._select_directory_macos(evil_dir)

    assert res is not None
    assert len(captured) == 1
    cmd = captured[0]
    assert evil_dir not in cmd[2]
    assert "do shell script" not in cmd[2]
    assert cmd[3] == "--"
    assert cmd[4] == evil_dir
