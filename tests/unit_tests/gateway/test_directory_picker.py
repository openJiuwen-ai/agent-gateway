# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""zenity / yad 目录与文件对话框共用的参数拼装与输出处理。"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agent_gateway.channel_manager.web import directory_picker


def _completed(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["dialog"], returncode=returncode, stdout=stdout, stderr=stderr,
    )


def _capture(monkeypatch: pytest.MonkeyPatch, completed: subprocess.CompletedProcess[str]) -> list:
    calls: list = []

    def _run(command, **kwargs):
        calls.append((list(command), kwargs))
        return completed

    monkeypatch.setattr(directory_picker, "run_dialog_capture", _run)
    return calls


@pytest.mark.parametrize(("func_name", "program", "select_flag"), [
    ("_try_zenity", "zenity", "--file-selection"),
    ("_try_yad", "yad", "--file"),
])
def test_directory_backends_pass_directory_flag_and_dialog_title(
        monkeypatch, func_name, program, select_flag,
) -> None:
    calls = _capture(monkeypatch, _completed(1))

    selected = getattr(directory_picker, func_name)(f"{os.sep}work{os.sep}")

    assert selected is None
    assert calls == [(
        [
            program,
            select_flag,
            "--directory",
            f"--title={directory_picker._DIALOG_TITLE}",
            f"--filename={os.sep}work{os.sep}",
        ],
        {},
    )]


@pytest.mark.parametrize(("func_name", "program", "select_flag"), [
    ("_try_zenity_file", "zenity", "--file-selection"),
    ("_try_yad_file", "yad", "--file"),
])
def test_file_backends_omit_directory_flag_and_use_the_given_title(
        monkeypatch, func_name, program, select_flag,
) -> None:
    calls = _capture(monkeypatch, _completed(1))

    selected = getattr(directory_picker, func_name)(f"{os.sep}work", "Pick a binary")

    assert selected is None
    assert calls == [(
        [
            program,
            select_flag,
            "--title=Pick a binary",
            f"--filename={os.sep}work{os.sep}",
        ],
        {},
    )]


def test_selection_is_normalized_to_an_absolute_path(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "picked"
    target.mkdir()
    _capture(monkeypatch, _completed(0, stdout=f"  {target}{os.sep}\n"))

    selected = directory_picker._try_zenity(str(tmp_path))

    assert selected == str(target.resolve())


def test_empty_stdout_is_treated_as_no_selection(monkeypatch) -> None:
    _capture(monkeypatch, _completed(0, stdout=""))

    assert directory_picker._try_yad_file(os.getcwd(), "Pick a binary") is None


@pytest.mark.parametrize(("func_name", "label"), [
    ("_try_zenity", "zenity failed"),
    ("_try_yad", "yad failed"),
    ("_try_zenity_file", "zenity failed"),
    ("_try_yad_file", "yad failed"),
])
def test_backend_failure_raises_its_own_label(monkeypatch, func_name, label) -> None:
    _capture(monkeypatch, _completed(2, stderr=""))
    func = getattr(directory_picker, func_name)

    with pytest.raises(RuntimeError, match=label):
        func("dir", "Pick a binary") if func_name.endswith("_file") else func("dir")


def test_kdialog_keeps_its_own_argument_shape(monkeypatch) -> None:
    calls = _capture(monkeypatch, _completed(1))

    assert directory_picker._try_kdialog(f"{os.sep}work") is None
    assert calls == [(
        [
            "kdialog",
            "--getexistingdirectory",
            f"{os.sep}work",
            "--title",
            directory_picker._DIALOG_TITLE,
        ],
        {},
    )]


def test_capture_errors_propagate(monkeypatch) -> None:
    def _run(command, **kwargs):
        raise subprocess.TimeoutExpired(cmd=command, timeout=1)

    monkeypatch.setattr(directory_picker, "run_dialog_capture", _run)

    with pytest.raises(subprocess.TimeoutExpired):
        directory_picker._try_zenity("dir")
