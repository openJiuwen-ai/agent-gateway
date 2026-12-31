import logging
import subprocess
import sys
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


def test_picker_tkinter_wrappers_use_shared_capture(monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append(kwargs)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(dialog_capture.subprocess, "run", fake_run)

    from agent_gateway.channel_manager.web import directory_picker, file_picker

    assert directory_picker.run_dialog_capture is dialog_capture.run_dialog_capture
    assert file_picker.run_dialog_capture is dialog_capture.run_dialog_capture
    assert directory_picker._try_tkinter_subprocess(".") is None
    assert file_picker._try_tkinter_subprocess_files(initial_dir=".", allow_multiple=False) is None

    assert len(calls) == 2
    for kwargs in calls:
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["errors"] == "replace"
        assert kwargs["timeout"] == 600.0
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


@pytest.mark.parametrize("extensions", [[".CSV", "xlsx", ".CustomData", "csv"], None])
def test_macos_file_picker_retries_without_default_folder(monkeypatch, tmp_path, extensions):
    from agent_gateway.channel_manager.web import directory_picker

    selected = tmp_path / ("sample.CustomData" if extensions else "executable")
    capture = Mock(side_effect=[
        subprocess.CompletedProcess(["osascript"], 1, stderr="invalid default location"),
        subprocess.CompletedProcess(["osascript"], 0, stdout=f"{selected}\n"),
    ])
    monkeypatch.setattr(directory_picker, "sys", Mock(platform="darwin"))
    monkeypatch.setattr(dialog_capture.subprocess, "run", capture)
    result = directory_picker.select_file_from_request(
        initial_path=str(tmp_path), initial_dir=None, title='Choose "data"', extensions=extensions,
    )
    assert result == str(selected.resolve())
    scripts = [call.args[0][-1] for call in capture.call_args_list]
    assert len(scripts) == 2
    assert "default location" in scripts[0]
    assert "default location" not in scripts[1]
    for script in scripts:
        assert r'with prompt "Choose \"data\""' in script
        if extensions:
            assert 'of type {"csv", "xlsx", "customdata"}' in script
        else:
            assert "of type" not in script


@pytest.mark.parametrize(("extensions", "patterns"), [(("csv", "xlsx"), "*.csv *.CSV *.xlsx *.XLSX"), ((), "")])
def test_linux_file_picker_keeps_filter_on_backend_fallback(monkeypatch, extensions, patterns):
    from agent_gateway.channel_manager.web import directory_picker

    commands = []

    def capture(command, **kwargs):
        commands.append(command)
        if command[0] == sys.executable:
            assert kwargs["env"]["JIUWEN_FILE_PICKER_PATTERNS"] == patterns
            return subprocess.CompletedProcess(command, 1)
        return subprocess.CompletedProcess(command, 2)

    monkeypatch.setattr(directory_picker, "sys", Mock(platform="linux", executable=sys.executable))
    monkeypatch.setattr(directory_picker.shutil, "which", lambda name: name)
    monkeypatch.setattr(directory_picker, "run_dialog_capture", capture)
    assert directory_picker.select_file_native(extensions=extensions) is None
    assert [command[0] for command in commands] == ["zenity", "kdialog", "yad", sys.executable]
    expected = [f"--file-filter=Supported files | {patterns}"] if patterns else []
    for command in (commands[0], commands[2]):
        assert [arg for arg in command if arg.startswith("--file-filter")] == expected
    assert commands[1][3:-2] == ([patterns] if patterns else [])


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
