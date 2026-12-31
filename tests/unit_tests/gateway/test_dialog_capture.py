import logging
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.web import dialog_capture


def test_run_dialog_capture_forwards_subprocess_options(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(dialog_capture.subprocess, "run", fake_run)

    dialog_capture.run_dialog_capture(["zenity"], timeout=12.5)

    assert calls == [
        (
            ["zenity"],
            {
                "check": False,
                "capture_output": True,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "timeout": 12.5,
                "env": None,
            },
        )
    ]


def test_run_dialog_capture_decodes_utf8_path_and_replaces_invalid_bytes():
    data = "目录/文件.txt".encode("utf-8") + b"\xff"
    script = f"import sys; sys.stdout.buffer.write({data!r})"

    completed = dialog_capture.run_dialog_capture([sys.executable, "-c", script])

    assert completed.returncode == 0
    assert completed.stdout == "目录/文件.txt\ufffd"


def test_run_dialog_capture_forwards_env(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(dialog_capture.subprocess, "run", fake_run)
    env = {"PYTHONIOENCODING": "utf-8"}

    dialog_capture.run_dialog_capture(["python", "-c", "pass"], env=env)

    assert calls[0]["env"] is env
    assert calls[0]["timeout"] == 600.0


def test_tkinter_pickers_use_shared_capture(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(dialog_capture.subprocess, "run", fake_run)

    from agent_gateway.channel_manager.web import directory_picker, file_picker

    monkeypatch.setattr(directory_picker.shutil, "which", lambda name: None)
    assert directory_picker.run_dialog_capture is dialog_capture.run_dialog_capture
    assert file_picker.run_dialog_capture is dialog_capture.run_dialog_capture
    assert directory_picker._select_directory_linux(".") is None
    assert directory_picker._select_file_linux(".", "Browse") is None
    assert file_picker._try_tkinter_subprocess_files(initial_dir=".", allow_multiple=False) is None

    assert len(calls) == 3
    for kwargs in calls:
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        assert kwargs["timeout"] == 600.0
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


@pytest.mark.parametrize("expected_mode", ["DIR", "FILE"])
def test_linux_tk_child_uses_the_requested_single_picker(monkeypatch, expected_mode):
    from agent_gateway.channel_manager.web import directory_picker

    # Exercise the actual child script without importing Tk or opening a window.
    fake_tk = """
import sys
from unittest.mock import Mock
root = Mock()
root.destroy.side_effect = lambda: sys.stderr.write('destroyed')
tk = sys.modules['tkinter'] = Mock()
tk.Tk.return_value = root
def ask(*, parent, initialdir, title, mustexist=False):
    assert parent is root and initialdir == '起始 目录'
    root.withdraw.assert_called_once_with()
    return '已选目录' if mustexist is True and title == '选择项目目录' else ''
tk.filedialog.askdirectory = ask
def open_file(*, parent, initialdir, title):
    assert parent is root and initialdir == '起始 目录'
    root.withdraw.assert_called_once_with()
    return '已选文件' if title == '选择 "程序"' else ''
tk.filedialog.askopenfilename = open_file
"""

    def capture(command, *, env):
        assert command[-1] == expected_mode
        command[2] = fake_tk + command[2]
        completed = dialog_capture.run_dialog_capture(command, env=env)
        assert completed.returncode == 0, completed.stderr
        assert completed.stderr == "destroyed"
        return completed

    monkeypatch.setattr(directory_picker, "run_dialog_capture", capture)
    monkeypatch.setattr(directory_picker.shutil, "which", lambda name: None)
    if expected_mode == "DIR":
        selected = directory_picker._select_directory_linux("起始 目录")
        assert selected == str(Path("已选目录").resolve())
    else:
        selected = directory_picker._select_file_linux("起始 目录", '选择 "程序"')
        assert selected == str(Path("已选文件").resolve())


def test_filtered_macos_file_picker_keeps_filter_without_default_folder(monkeypatch):
    from agent_gateway.channel_manager.web import directory_picker

    capture = Mock(return_value=None)
    monkeypatch.setattr(directory_picker, "sys", Mock(platform="darwin"))
    monkeypatch.setattr(directory_picker, "run_osascript_dialog", capture)
    assert directory_picker.select_file_native(title='Choose "data"', extensions=("csv", "xlsx")) is None
    scripts, = capture.call_args.args
    assert len(scripts) == 2
    for script in scripts:
        assert 'of type {"csv", "xlsx"}' in script
        assert r'with prompt "Choose \"data\""' in script


def test_filtered_linux_file_picker_keeps_filter_on_backend_fallback(monkeypatch):
    from agent_gateway.channel_manager.web import directory_picker

    commands = []

    def capture(command, **kwargs):
        commands.append(command)
        if command[0] == sys.executable:
            assert kwargs["env"]["JIUWEN_FILE_PICKER_PATTERNS"] == "*.csv *.CSV *.xlsx *.XLSX"
            return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 2)

    monkeypatch.setattr(directory_picker, "sys", Mock(platform="linux", executable=sys.executable))
    monkeypatch.setattr(directory_picker.shutil, "which", lambda name: name)
    monkeypatch.setattr(directory_picker, "run_dialog_capture", capture)
    assert directory_picker.select_file_native(extensions=("csv", "xlsx")) is None
    assert [command[0] for command in commands] == ["zenity", "kdialog", "yad", sys.executable]
    assert "--file-filter=*.csv *.CSV *.xlsx *.XLSX" in commands[0]
    assert commands[1][3] == "*.csv *.CSV *.xlsx *.XLSX"
    assert "--file-filter=*.csv *.CSV *.xlsx *.XLSX" in commands[2]


def test_decode_dialog_stdout_handles_ok_cancel_and_error():
    ok_proc = subprocess.CompletedProcess(["zenity"], 0, stdout="/tmp/demo\n")
    assert dialog_capture.decode_dialog_stdout(ok_proc, failure_label="zenity failed") == "/tmp/demo\n"

    cancel_proc = subprocess.CompletedProcess(["zenity"], 1, stdout="")
    assert dialog_capture.decode_dialog_stdout(cancel_proc, failure_label="zenity failed") is None

    err_proc = subprocess.CompletedProcess(["zenity"], 2, stderr="  boom  ")
    with pytest.raises(RuntimeError, match="boom"):
        dialog_capture.decode_dialog_stdout(err_proc, failure_label="zenity failed")

    empty_err = subprocess.CompletedProcess(["zenity"], 2, stderr="   ")
    with pytest.raises(RuntimeError, match="zenity failed"):
        dialog_capture.decode_dialog_stdout(empty_err, failure_label="zenity failed")


def test_run_tk_dialog_converts_root_creation_failures_and_destroys_root(monkeypatch):
    tkinter = pytest.importorskip("tkinter")

    def fail_root():
        raise tkinter.TclError("no display")

    monkeypatch.setattr(tkinter, "Tk", fail_root)
    with pytest.raises(RuntimeError, match="file picker unavailable: no display") as exc_info:
        dialog_capture.run_tk_dialog(picker_label="file picker", ask_fn=lambda root, dialog: root)
    assert isinstance(exc_info.value.__cause__, tkinter.TclError)

    root = Mock()
    monkeypatch.setattr(tkinter, "Tk", lambda: root)
    result = dialog_capture.run_tk_dialog(picker_label="file picker", ask_fn=lambda item, dialog: item is root)

    assert result is True
    root.withdraw.assert_called_once_with()
    root.destroy.assert_called_once_with()


def test_run_osascript_dialog_retries_plain_script_and_handles_cancel():
    attempts: list[list[str]] = []
    responses = iter(
        [
            subprocess.CompletedProcess(["osascript"], 1, stderr="invalid default location"),
            subprocess.CompletedProcess(["osascript"], 0, stdout="/Users/test/docs\n"),
        ]
    )

    def fake_capture(cmd):
        attempts.append(cmd)
        return next(responses)

    out = dialog_capture.run_osascript_dialog(
        ("script-default", "script-plain"), picker_label="directory picker", capture_fn=fake_capture,
    )
    assert out == "/Users/test/docs\n"
    assert len(attempts) == 2

    canceled = dialog_capture.run_osascript_dialog(
        ("script-default", "script-plain"), picker_label="file picker",
        capture_fn=lambda cmd: subprocess.CompletedProcess(cmd, 1, stderr="User canceled (-128)"),
    )
    assert canceled is None


def test_run_linux_dialog_backends_falls_back_and_aborts_on_timeout():
    log = logging.getLogger("test.dialog_capture")
    called: list[str] = []

    def fail_zenity():
        called.append("zenity")
        raise RuntimeError("display missing")

    def ok_tkinter():
        called.append("tkinter")
        return "/home/demo"

    result = dialog_capture.run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", fail_zenity),
            ("kdialog", "kdialog", lambda: "/unused"),
            ("tkinter", None, ok_tkinter),
        ),
        picker_label="directory picker",
        fallback_hint="fallback hint",
        log=log,
        log_prefix="[picker] failed",
        which_fn=lambda name: "/usr/bin/zenity" if name == "zenity" else None,
    )
    assert result == "/home/demo"
    assert called == ["zenity", "tkinter"]

    def timeout_backend():
        raise subprocess.TimeoutExpired(["zenity"], 600.0)

    with pytest.raises(RuntimeError, match="file picker timed out"):
        dialog_capture.run_linux_dialog_backends(
            candidates=(("zenity", None, timeout_backend),),
            picker_label="file picker",
            fallback_hint="fallback hint",
            log=log,
            log_prefix="[picker] failed",
        )
