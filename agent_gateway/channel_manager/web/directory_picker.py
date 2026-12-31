# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""浏览器 / Web 通道使用的本机目录选择器（非 pywebview）。

策略：
- Windows：沿用 tkinter 文件夹对话框（当前实现）
- macOS：osascript（独立进程）
- Linux：zenity → kdialog → yad → tkinter 子进程（均在独立进程，
  避免 ``asyncio.to_thread`` 工作线程里创建 ``Tk()``）
- 均不可用时抛出 ``RuntimeError``，由前端回落到「手填绝对路径」
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sys
from pathlib import Path

from agent_gateway.channel_manager.web.dialog_capture import (
    decode_dialog_stdout,
    run_dialog_capture,
    run_linux_dialog_backends,
    run_osascript_dialog,
    run_tk_dialog,
)

logger = logging.getLogger(__name__)

_DIALOG_TITLE = "选择项目目录"
_FILE_DIALOG_TITLE = "Select executable file"


class InvalidFileSelection(ValueError):
    """The requested file filter or the selected file violates the single-file contract."""


def _normalize_extensions(extensions: object) -> tuple[str, ...]:
    if extensions is None:
        return ()
    if not isinstance(extensions, list):
        raise InvalidFileSelection("extensions must be an array of file extensions")
    normalized = []
    for item in extensions:
        suffix = item.strip().removeprefix(".") if isinstance(item, str) else ""
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_+-]*", suffix):
            raise InvalidFileSelection("extensions must contain simple file extensions without paths or wildcards")
        normalized.append(suffix.lower())
    return tuple(dict.fromkeys(normalized))


def _file_initial_dir(initial_path: str | None, initial_dir: str | None) -> str | None:
    if initial_path and initial_path.strip():
        try:
            candidate = Path(initial_path.strip()).expanduser()
            if candidate.is_dir():
                return str(candidate)
            if candidate.parent.is_dir():
                return str(candidate.parent)
        except (OSError, RuntimeError, ValueError):
            logger.debug("Cannot resolve the initial file path", exc_info=True)
    return initial_dir.strip() if initial_dir else None


def select_file_from_request(
    *, initial_path: str | None, initial_dir: str | None, title: str | None, extensions: object,
) -> str | None:
    """Resolve the start directory and apply only this request's extension filter off the event loop."""
    suffixes = _normalize_extensions(extensions)
    start = _file_initial_dir(initial_path, initial_dir)
    prompt = title.strip() if title else None
    if not suffixes:
        return select_file_native(initial_dir=start, title=prompt)

    selected = select_file_native(initial_dir=start, title=prompt, extensions=suffixes)
    if selected and Path(selected).suffix[1:].lower() not in suffixes:
        raise InvalidFileSelection("selected file does not match the requested extensions")
    return selected


def _resolve_initial_dir(initial_dir: str | None) -> str:
    if initial_dir:
        candidate = Path(initial_dir).expanduser()
        if candidate.is_dir():
            try:
                return str(candidate.resolve())
            except Exception:  # noqa: BLE001
                return str(candidate)
    return str(Path.home())


def _normalize_selected(selected: str | None) -> str | None:
    if not selected:
        return None
    path = Path(str(selected).strip()).expanduser()
    if not str(path):
        return None
    try:
        return str(path.resolve())
    except Exception:  # noqa: BLE001
        return str(path)


def _select_directory_windows_tk(initial_dir: str) -> str | None:
    """Windows：保留 tkinter 实现。"""
    selected = run_tk_dialog(
        picker_label="directory picker",
        ask_fn=lambda root, filedialog: filedialog.askdirectory(
            parent=root, initialdir=initial_dir, mustexist=True, title=_DIALOG_TITLE,
        ),
    )
    return _normalize_selected(selected)


def _select_file_windows_tk(initial_dir: str, title: str, extensions: tuple[str, ...]) -> str | None:
    """Open a native file picker on Windows."""
    filetypes = [("Executable files", "*.exe"), ("All files", "*.*")]
    if extensions:
        filetypes = [("Supported files", tuple(f"*.{ext}" for ext in extensions))]
    selected = run_tk_dialog(
        picker_label="file picker",
        ask_fn=lambda root, filedialog: filedialog.askopenfilename(
            parent=root, initialdir=initial_dir, title=title, filetypes=filetypes,
        ),
    )
    return _normalize_selected(selected)


def _select_directory_macos(initial_dir: str) -> str | None:
    """macOS：AppleScript choose folder（独立进程，可在工作线程调用）。"""
    script_with_default = (
        f'set defaultFolder to POSIX file "{initial_dir}"\n'
        f'set chosenFolder to choose folder with prompt "{_DIALOG_TITLE}" default location defaultFolder\n'
        "POSIX path of chosenFolder"
    )
    script_plain = (
        f'set chosenFolder to choose folder with prompt "{_DIALOG_TITLE}"\n'
        "POSIX path of chosenFolder"
    )
    stdout = run_osascript_dialog((script_with_default, script_plain), picker_label="directory picker")
    return _normalize_selected(stdout)


def _select_file_macos(initial_dir: str, title: str, extensions: tuple[str, ...]) -> str | None:
    """Open a native file picker on macOS."""
    choose = f"choose file with prompt {json.dumps(title, ensure_ascii=False)}"
    if extensions:
        # AppleScript accepts bare extensions as well as UTIs. Keep custom suffixes specific.
        choose += " of type {" + ", ".join(json.dumps(ext) for ext in extensions) + "}"
    script_with_default = (
        f"set defaultFolder to POSIX file {json.dumps(initial_dir, ensure_ascii=False)}\n"
        f"set chosenFile to {choose} default location defaultFolder\n"
        "POSIX path of chosenFile"
    )
    script_plain = f"set chosenFile to {choose}\nPOSIX path of chosenFile"
    stdout = run_osascript_dialog((script_with_default, script_plain), picker_label="file picker")
    return _normalize_selected(stdout)


def _try_zenity(initial_dir: str) -> str | None:
    completed = run_dialog_capture(
        [
            "zenity",
            "--file-selection",
            "--directory",
            f"--title={_DIALOG_TITLE}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        ],
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="zenity failed"))


def _try_kdialog(initial_dir: str) -> str | None:
    completed = run_dialog_capture(
        ["kdialog", "--getexistingdirectory", initial_dir, "--title", _DIALOG_TITLE],
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="kdialog failed"))


def _try_yad(initial_dir: str) -> str | None:
    completed = run_dialog_capture(
        [
            "yad",
            "--file",
            "--directory",
            f"--title={_DIALOG_TITLE}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        ],
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="yad failed"))


def _gtk_file_filter_args(patterns: str) -> list[str]:
    return [f"--file-filter=Supported files | {patterns}"] if patterns else []


def _try_zenity_file(initial_dir: str, title: str, patterns: str) -> str | None:
    completed = run_dialog_capture(
        [
            "zenity",
            "--file-selection",
            f"--title={title}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
            *_gtk_file_filter_args(patterns),
        ],
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="zenity failed"))


def _try_kdialog_file(initial_dir: str, title: str, patterns: str) -> str | None:
    completed = run_dialog_capture(
        ["kdialog", "--getopenfilename", initial_dir, *([patterns] if patterns else []), "--title", title],
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="kdialog failed"))


def _try_yad_file(initial_dir: str, title: str, patterns: str) -> str | None:
    completed = run_dialog_capture(
        [
            "yad",
            "--file",
            f"--title={title}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
            *_gtk_file_filter_args(patterns),
        ],
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="yad failed"))


def _try_tkinter_subprocess(initial_dir: str) -> str | None:
    """在独立子进程中跑 tkinter，保证 Tk 位于该进程主线程。

    可安全从 ``asyncio.to_thread`` 工作线程调用，适用于 Ubuntu 等未安装
    zenity/kdialog、但已安装 ``python3-tk`` 的桌面环境。
    """
    env = os.environ.copy()
    # The child writes the selected path to stdout; pin its stream encoding so
    # the parent can decode it deterministically (see the run() call below).
    env["PYTHONIOENCODING"] = "utf-8"
    env["JIUWEN_DIR_PICKER_INITIAL"] = initial_dir
    env["JIUWEN_DIR_PICKER_TITLE"] = _DIALOG_TITLE
    script = r"""
import os, sys
try:
    import tkinter as tk
    from tkinter import filedialog
except Exception as exc:
    sys.stderr.write(f"tkinter unavailable: {exc}\n")
    sys.exit(2)

initial = os.environ.get("JIUWEN_DIR_PICKER_INITIAL") or str(os.path.expanduser("~"))
title = os.environ.get("JIUWEN_DIR_PICKER_TITLE") or "Select Directory"
root = tk.Tk()
root.withdraw()
try:
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        root.lift()
        root.focus_force()
    except Exception:
        pass
    selected = filedialog.askdirectory(
        parent=root,
        initialdir=initial,
        mustexist=True,
        title=title,
    )
finally:
    try:
        root.destroy()
    except Exception:
        pass

if selected:
    sys.stdout.write(selected)
    sys.exit(0)
sys.exit(1)
"""
    completed = run_dialog_capture(
        [sys.executable, "-c", script],
        # PYTHONIOENCODING above makes the child encode its stdout as UTF-8.
        env=env,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="tkinter subprocess failed"))


def _try_tkinter_file_subprocess(initial_dir: str, title: str, patterns: str) -> str | None:
    """Run tkinter in a separate process so Tk is created on that process main thread."""
    env = os.environ.copy()
    # The child writes the selected path to stdout; pin its stream encoding so
    # the parent can decode it deterministically (see the run() call below).
    env["PYTHONIOENCODING"] = "utf-8"
    env["JIUWEN_FILE_PICKER_INITIAL"] = initial_dir
    env["JIUWEN_FILE_PICKER_TITLE"] = title
    env["JIUWEN_FILE_PICKER_PATTERNS"] = patterns
    script = r"""
import os, sys
try:
    import tkinter as tk
    from tkinter import filedialog
except Exception as exc:
    sys.stderr.write(f"tkinter unavailable: {exc}\n")
    sys.exit(2)

initial = os.environ.get("JIUWEN_FILE_PICKER_INITIAL") or str(os.path.expanduser("~"))
title = os.environ.get("JIUWEN_FILE_PICKER_TITLE") or "Select File"
root = tk.Tk()
root.withdraw()
try:
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        root.lift()
        root.focus_force()
    except Exception:
        pass
    patterns = os.environ["JIUWEN_FILE_PICKER_PATTERNS"].split()
    options = {"filetypes": [("Supported files", tuple(patterns))]} if patterns else {}
    selected = filedialog.askopenfilename(parent=root, initialdir=initial, title=title, **options)
finally:
    try:
        root.destroy()
    except Exception:
        pass

if selected:
    sys.stdout.write(selected)
    sys.exit(0)
sys.exit(1)
"""
    completed = run_dialog_capture(
        [sys.executable, "-c", script],
        # PYTHONIOENCODING above makes the child encode its stdout as UTF-8.
        env=env,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="tkinter subprocess failed"))


def _select_directory_linux(initial_dir: str) -> str | None:
    """Linux：依次尝试 zenity / kdialog / yad / tkinter 子进程。"""
    return run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", lambda: _try_zenity(initial_dir)),
            ("kdialog", "kdialog", lambda: _try_kdialog(initial_dir)),
            ("yad", "yad", lambda: _try_yad(initial_dir)),
            # Ubuntu 桌面通常有 python3-tk；即使没有 zenity 也可弹窗
            ("tkinter", None, lambda: _try_tkinter_subprocess(initial_dir)),
        ),
        picker_label="directory picker",
        fallback_hint="fallback to typing an absolute path in the UI",
        log=logger,
        log_prefix="[directory_picker] linux backend failed",
        which_fn=shutil.which,
    )


def _select_file_linux(initial_dir: str, title: str, extensions: tuple[str, ...] = ()) -> str | None:
    """Try Linux native file picker backends in order."""
    # GTK globs are case-sensitive and do not support character classes.
    globs = (f"*.{suffix}" for ext in extensions for suffix in (ext, ext.upper()))
    patterns = " ".join(dict.fromkeys(globs))
    return run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", lambda: _try_zenity_file(initial_dir, title, patterns)),
            ("kdialog", "kdialog", lambda: _try_kdialog_file(initial_dir, title, patterns)),
            ("yad", "yad", lambda: _try_yad_file(initial_dir, title, patterns)),
            ("tkinter", None, lambda: _try_tkinter_file_subprocess(initial_dir, title, patterns)),
        ),
        picker_label="file picker",
        fallback_hint="fallback to typing an absolute path in the UI",
        log=logger,
        log_prefix="[directory_picker] linux file backend failed",
        which_fn=shutil.which,
    )


def select_directory_native(*, initial_dir: str | None = None) -> str | None:
    """打开本机系统文件夹对话框，返回选中目录的绝对路径。

    - Windows：tkinter
    - macOS：osascript
    - Linux：zenity / kdialog / yad / tkinter 子进程
    - 其它平台或工具缺失：抛 ``RuntimeError``，前端回落手填绝对路径

    用户取消时返回 ``None``。
    """
    start_dir = _resolve_initial_dir(initial_dir)

    if sys.platform == "win32":
        return _select_directory_windows_tk(start_dir)
    if sys.platform == "darwin":
        return _select_directory_macos(start_dir)
    if sys.platform.startswith("linux"):
        return _select_directory_linux(start_dir)

    raise RuntimeError(
        f"directory picker unavailable on platform {sys.platform!r}; "
        "fallback to typing an absolute path in the UI"
    )


def select_file_native(
    *, initial_dir: str | None = None, title: str | None = None, extensions: tuple[str, ...] = (),
) -> str | None:
    """Open a native file picker and return the selected absolute path.

    Extensions are normalized suffixes without dots. The caller validates
    the selection, including any domain-specific executable checks.
    """
    start_dir = _resolve_initial_dir(initial_dir)
    dialog_title = title.strip() if isinstance(title, str) and title.strip() else _FILE_DIALOG_TITLE

    if sys.platform == "win32":
        return _select_file_windows_tk(start_dir, dialog_title, extensions)
    if sys.platform == "darwin":
        return _select_file_macos(start_dir, dialog_title, extensions)
    if sys.platform.startswith("linux"):
        return _select_file_linux(start_dir, dialog_title, extensions)

    raise RuntimeError(
        f"file picker unavailable on platform {sys.platform!r}; "
        "fallback to typing an absolute path in the UI"
    )
