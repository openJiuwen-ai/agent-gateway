import json
import logging
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.web import dialog_capture, tk_dialog


def test_applescript_literal_escapes_quotes_and_backslashes():
    assert dialog_capture.applescript_literal('x" & (do shell script "id") & "') == (
        'x\\" & (do shell script \\"id\\") & \\"'
    )
    assert dialog_capture.applescript_literal("a\\b") == "a\\\\b"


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
        return subprocess.CompletedProcess(command, 0, stdout='{"cancelled": true, "paths": []}')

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
        assert kwargs["timeout"] == dialog_capture.DEFAULT_DIALOG_TIMEOUT_SECONDS
        assert kwargs["env"]["PYTHONIOENCODING"] == "utf-8"


def test_linux_tk_fallbacks_use_module_entry_and_requested_mode(monkeypatch):
    from agent_gateway.channel_manager.web import directory_picker

    calls: list[dict] = []

    def fake_run(**kwargs):
        calls.append(kwargs)
        return ["/tmp/picked"]

    monkeypatch.setattr(directory_picker, "run_tk_picker_subprocess", fake_run)
    monkeypatch.setattr(directory_picker.shutil, "which", lambda name: None)

    assert directory_picker._select_directory_linux("起始 目录") == str(Path("/tmp/picked"))
    assert directory_picker._select_file_linux("起始 目录", '选择 "程序"') == str(Path("/tmp/picked"))

    assert calls[0]["mode"] == "directory" and calls[0]["title"] == directory_picker._DIALOG_TITLE
    assert calls[1]["mode"] == "single_path" and calls[1]["title"] == '选择 "程序"'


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
    tk_calls = []

    def capture(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 2)

    def fake_tk(**kwargs):
        tk_calls.append(kwargs)
        return []

    monkeypatch.setattr(directory_picker, "sys", Mock(platform="linux"))
    monkeypatch.setattr(directory_picker.shutil, "which", lambda name: name)
    monkeypatch.setattr(directory_picker, "run_dialog_capture", capture)
    monkeypatch.setattr(directory_picker, "run_tk_picker_subprocess", fake_tk)
    assert directory_picker.select_file_native(extensions=("csv", "xlsx")) is None
    assert [command[0] for command in commands] == ["zenity", "kdialog", "yad"]
    assert "--file-filter=*.csv *.CSV *.xlsx *.XLSX" in commands[0]
    assert commands[1][3] == "*.csv *.CSV *.xlsx *.XLSX"
    assert "--file-filter=*.csv *.CSV *.xlsx *.XLSX" in commands[2]
    assert tk_calls[0]["mode"] == "single_path"
    assert tk_calls[0]["filetypes"] == [
        ("Supported files", ("*.csv", "*.CSV", "*.xlsx", "*.XLSX"))
    ]


def test_decode_dialog_stdout_handles_ok_cancel_and_error():
    ok_proc = subprocess.CompletedProcess(["zenity"], 0, stdout="/tmp/demo\n")
    assert dialog_capture.decode_dialog_stdout(ok_proc, failure_label="zenity failed") == "/tmp/demo\n"

    cancel_proc = subprocess.CompletedProcess(["zenity"], 1, stdout="")
    assert dialog_capture.decode_dialog_stdout(cancel_proc, failure_label="zenity failed") is None

    err_proc = subprocess.CompletedProcess(["zenity"], 2, stderr="  boom  ")
    with pytest.raises(RuntimeError, match="zenity failed") as exc_info:
        dialog_capture.decode_dialog_stdout(err_proc, failure_label="zenity failed")
    assert "boom" not in str(exc_info.value)

    empty_err = subprocess.CompletedProcess(["zenity"], 2, stderr="   ")
    with pytest.raises(RuntimeError, match="zenity failed"):
        dialog_capture.decode_dialog_stdout(empty_err, failure_label="zenity failed")


def test_run_tk_picker_subprocess_invokes_module_and_parses_json(monkeypatch):
    seen: dict = {}

    def fake_capture(command, **kwargs):
        seen["command"] = command
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout='{"cancelled": false, "paths": ["C:/a b/中文.txt"]}')

    monkeypatch.setattr(dialog_capture, "run_dialog_capture", fake_capture)

    def resolve(command, env):
        seen["resolved_env"] = dict(env)
        return ["base-python", *command[1:]]

    result = dialog_capture.run_tk_picker_subprocess(
        mode="single_path", initial_dir="C:/work", title='Pick "tool"',
        picker_label="file picker", filetypes=[("Executable files", "*.exe")],
        command_resolver=resolve,
    )

    assert result == ["C:/a b/中文.txt"]
    assert seen["command"] == [
        "base-python", "-m", "agent_gateway.channel_manager.web.tk_dialog",
    ]
    payload = json.loads(seen["kwargs"]["env"][tk_dialog.REQUEST_ENV_KEY])
    assert payload == {
        "mode": "single_path", "initial_dir": "C:/work", "title": 'Pick "tool"',
        "allow_multiple": False, "filetypes": [["Executable files", "*.exe"]],
    }
    assert seen["kwargs"]["env"]["PYTHONIOENCODING"] == "utf-8"
    assert seen["resolved_env"]["JIUWEN_NATIVE_PICKER_REQUEST"]

    monkeypatch.setattr(
        dialog_capture, "run_dialog_capture",
        lambda command, **kw: subprocess.CompletedProcess(command, 0, stdout='{"cancelled": true, "paths": []}'),
    )
    assert dialog_capture.run_tk_picker_subprocess(
        mode="directory", initial_dir="C:/work", title="t", picker_label="directory picker",
    ) is None


def test_run_dialog_capture_converts_timeout(monkeypatch):
    def fake_run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 560)

    monkeypatch.setattr(dialog_capture.subprocess, "run", fake_run)
    with pytest.raises(dialog_capture.NativePickerTimeoutError) as exc_info:
        dialog_capture.run_dialog_capture(["zenity"])
    assert isinstance(exc_info.value.__cause__, subprocess.TimeoutExpired)


def test_run_tk_picker_subprocess_timeout_error_and_invalid_output(monkeypatch):
    def timeout_capture(command, **kwargs):
        raise dialog_capture.NativePickerTimeoutError("native dialog timed out")

    monkeypatch.setattr(dialog_capture, "run_dialog_capture", timeout_capture)
    with pytest.raises(dialog_capture.NativePickerTimeoutError):
        dialog_capture.run_tk_picker_subprocess(
            mode="directory", initial_dir="C:/work", title="t", picker_label="directory picker",
        )

    monkeypatch.setattr(
        dialog_capture, "run_dialog_capture",
        lambda command, **kw: subprocess.CompletedProcess(command, 2, stderr="tcl failed"),
    )
    with pytest.raises(RuntimeError, match="unavailable \\(exit code 2\\)"):
        dialog_capture.run_tk_picker_subprocess(
            mode="directory", initial_dir="C:/work", title="t", picker_label="directory picker",
        )

    for bad_stdout in ("not-json", '{"paths": "not-list"}'):
        monkeypatch.setattr(
            dialog_capture, "run_dialog_capture",
            lambda command, _out=bad_stdout, **kw: subprocess.CompletedProcess(command, 0, stdout=_out),
        )
        with pytest.raises(RuntimeError, match="invalid picker output"):
            dialog_capture.run_tk_picker_subprocess(
                mode="directory", initial_dir="C:/work", title="t", picker_label="directory picker",
            )


@pytest.mark.parametrize(
    "mode, allow_multiple, expected_fn, raw_return, expected_paths, cancelled",
    [
        ("directory", False, "askdirectory", "/tmp/picked", ["/tmp/picked"], False),
        ("single_path", False, "askopenfilename", "/tmp/a.exe", ["/tmp/a.exe"], False),
        ("attachments", True, "askopenfilenames", ("/tmp/a.txt", "/tmp/b.txt"), ["/tmp/a.txt", "/tmp/b.txt"], False),
        ("attachments", False, "askopenfilename", "", [], True),
    ],
)
def test_tk_dialog_entry_dispatches_modes(
    monkeypatch, capsys, mode, allow_multiple, expected_fn, raw_return, expected_paths, cancelled,
):
    tkinter = pytest.importorskip("tkinter")
    from tkinter import filedialog

    root = Mock()
    monkeypatch.setattr(tkinter, "Tk", Mock(return_value=root))
    ask = Mock(return_value=raw_return)
    for name in ("askdirectory", "askopenfilename", "askopenfilenames"):
        monkeypatch.setattr(filedialog, name, ask if name == expected_fn else Mock())
    monkeypatch.setenv(tk_dialog.REQUEST_ENV_KEY, json.dumps({
        "mode": mode, "initial_dir": "/tmp", "title": "标题", "allow_multiple": allow_multiple,
    }))

    assert tk_dialog.main() == 0
    assert json.loads(capsys.readouterr().out) == {"cancelled": cancelled, "paths": expected_paths}
    _, kwargs = ask.call_args
    assert kwargs["title"] == "标题" and kwargs["initialdir"] == "/tmp"
    if mode == "directory":
        assert kwargs["mustexist"] is True
    root.destroy.assert_called_once_with()


def test_tk_dialog_entry_root_failure_returns_nonzero_without_stdout(monkeypatch, capsys):
    tkinter = pytest.importorskip("tkinter")

    def fail_root():
        raise tkinter.TclError("no display /secret/path")

    monkeypatch.setattr(tkinter, "Tk", fail_root)
    monkeypatch.setenv(tk_dialog.REQUEST_ENV_KEY, json.dumps({"mode": "directory", "initial_dir": "/tmp"}))

    assert tk_dialog.main() == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "TclError" in captured.err and "/secret/path" not in captured.err


def test_run_osascript_dialog_retries_plain_script_and_handles_cancel():
    attempts: list[list[str]] = []
    responses = iter(
        [
            subprocess.CompletedProcess(["osascript"], 1, stderr="invalid default location"),
            subprocess.CompletedProcess(["osascript"], 0, stdout="/Users/test/docs\n"),
        ]
    )

    def fake_capture(cmd, **kwargs):
        attempts.append(cmd)
        return next(responses)

    out = dialog_capture.run_osascript_dialog(
        ("script-default", "script-plain"), picker_label="directory picker", capture_fn=fake_capture,
    )
    assert out == "/Users/test/docs\n"
    assert len(attempts) == 2

    canceled = dialog_capture.run_osascript_dialog(
        ("script-default", "script-plain"), picker_label="file picker",
        capture_fn=lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 1, stderr="User canceled (-128)"),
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
        raise dialog_capture.NativePickerTimeoutError("native dialog timed out")

    with pytest.raises(dialog_capture.NativePickerTimeoutError, match="timed out"):
        dialog_capture.run_linux_dialog_backends(
            candidates=(("zenity", None, timeout_backend),),
            picker_label="file picker",
            fallback_hint="fallback hint",
            log=log,
            log_prefix="[picker] failed",
        )


def test_run_linux_dialog_backends_uses_shared_deadline_and_skips_next_after_timeout(monkeypatch):
    log = logging.getLogger("test.dialog_capture")
    called: list[str] = []

    def fail_zenity():
        called.append("zenity")
        raise RuntimeError("display missing")

    def ok_tkinter():
        called.append("tkinter")
        return "/home/demo"

    deadline = dialog_capture.DialogDeadline(0.0)
    with pytest.raises(dialog_capture.NativePickerTimeoutError, match="timed out"):
        dialog_capture.run_linux_dialog_backends(
            candidates=(
                ("zenity", None, fail_zenity),
                ("tkinter", None, ok_tkinter),
            ),
            picker_label="directory picker",
            fallback_hint="fallback hint",
            log=log,
            log_prefix="[picker] failed",
            deadline=deadline,
        )
    assert called == []


def test_run_linux_dialog_backends_does_not_reset_budget_across_backends(monkeypatch):
    log = logging.getLogger("test.dialog_capture")
    ticks = iter([0.0, 1.0, 6.0])
    monkeypatch.setattr(dialog_capture.time, "monotonic", lambda: next(ticks))
    deadline = dialog_capture.DialogDeadline(5.0)
    called: list[str] = []

    def fail_zenity():
        called.append("zenity")
        raise RuntimeError("display missing")

    def ok_tkinter():
        called.append("tkinter")
        return "/home/demo"

    with pytest.raises(dialog_capture.NativePickerTimeoutError, match="timed out"):
        dialog_capture.run_linux_dialog_backends(
            candidates=(
                ("zenity", None, fail_zenity),
                ("tkinter", None, ok_tkinter),
            ),
            picker_label="directory picker",
            fallback_hint="fallback hint",
            log=log,
            log_prefix="[picker] failed",
            deadline=deadline,
        )
    assert called == ["zenity"]


def test_run_linux_dialog_backends_cancel_does_not_try_next_backend():
    log = logging.getLogger("test.dialog_capture")
    called: list[str] = []

    def cancel_zenity():
        called.append("zenity")
        return None

    def ok_tkinter():
        called.append("tkinter")
        return "/home/demo"

    result = dialog_capture.run_linux_dialog_backends(
        candidates=(
            ("zenity", None, cancel_zenity),
            ("tkinter", None, ok_tkinter),
        ),
        picker_label="directory picker",
        fallback_hint="fallback hint",
        log=log,
        log_prefix="[picker] failed",
    )
    assert result is None
    assert called == ["zenity"]


def test_backend_failure_logs_and_errors_hide_private_paths(caplog):
    private_path = "/home/secret-user/private-dir/file.txt"

    def failing_backend():
        raise RuntimeError(f"{private_path}: permission denied")

    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError) as exc_info:
            dialog_capture.run_linux_dialog_backends(
                candidates=(("zenity", None, failing_backend),),
                picker_label="file picker",
                fallback_hint="fallback",
                log=dialog_capture.logging.getLogger("test_dialog_capture"),
                log_prefix="[dialog_capture] linux backend failed",
                which_fn=lambda _name: "/usr/bin/zenity",
            )
    assert private_path not in str(exc_info.value)
    assert private_path not in caplog.text
    assert "zenity" in caplog.text and "RuntimeError" in caplog.text
