# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests preventing AppleScript injection in macOS directory/file pickers."""

from __future__ import annotations

import subprocess
from unittest.mock import patch

from agent_gateway.channel_manager.web import dialog_capture, directory_picker, file_picker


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


def test_select_file_and_directory_macos_fallback_plain_scripts_pass_prompt_via_argv() -> None:
    payload = '" & (do shell script "id") & "'
    evil_dir = '/nonexistent/" & (do shell script "whoami") & "'
    captured: list[list[str]] = []

    def fake_capture(argv, **kwargs):
        captured.append(list(argv))
        if len(captured) % 2 == 1:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="invalid default location")
        return subprocess.CompletedProcess(argv, 0, stdout="/tmp/picked\n", stderr="")

    with patch.object(dialog_capture.subprocess, "run", side_effect=fake_capture):
        assert directory_picker._select_file_macos(evil_dir, payload) is not None
        assert directory_picker._select_directory_macos(evil_dir) is not None

    assert len(captured) == 4
    # Fallback plain script for _select_file_macos passes prompt as item 1 of argv
    assert payload not in captured[1][2]
    assert captured[1][3:] == ["--", payload]
    # Fallback plain script for _select_directory_macos passes dialog title as item 1 of argv
    assert evil_dir not in captured[3][2]
    assert captured[3][3:] == ["--", directory_picker._DIALOG_TITLE]


def test_file_picker_select_files_macos_passes_dir_via_argv_and_falls_back() -> None:
    evil_dir = '/tmp/dir" & (do shell script "id") & "'
    captured: list[list[str]] = []

    def fake_capture(argv, **kwargs):
        captured.append(list(argv))
        if len(captured) == 1:
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="invalid default location")
        return subprocess.CompletedProcess(argv, 0, stdout="/tmp/picked.txt\n", stderr="")

    with patch.object(dialog_capture.subprocess, "run", side_effect=fake_capture):
        res = file_picker._select_files_macos(initial_dir=evil_dir, allow_multiple=True)

    assert res is not None
    assert len(captured) == 2
    first_cmd, fallback_cmd = captured
    assert evil_dir not in first_cmd[2]
    assert "do shell script" not in first_cmd[2]
    assert first_cmd[3:] == ["--", evil_dir, file_picker._DIALOG_TITLE]
    assert evil_dir not in fallback_cmd[2]
    assert fallback_cmd[3:] == ["--", file_picker._DIALOG_TITLE]
