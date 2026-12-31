# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""浏览器 / Web 通道使用的本机目录与 CLI 单文件选择器（非 pywebview）。

策略：
- Windows：目录和单文件均由调用方启动独立 Tk 子进程；目录由 Worker 调用，
  CLI 单文件由 Gateway 调用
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
from enum import Enum
from pathlib import Path
from typing import Any

from agent_gateway.channel_manager.web.dialog_capture import (
    NATIVE_PICKER_BUDGET_SECONDS,
    DialogDeadline,
    applescript_literal,
    decode_dialog_stdout,
    run_dialog_capture,
    run_linux_dialog_backends,
    run_osascript_dialog,
    run_tk_picker_subprocess,
)

logger = logging.getLogger(__name__)

_DIALOG_TITLE = "选择项目目录"
_FILE_DIALOG_TITLE = "Select executable file"

CommandResolver = Any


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


def _select_directory_windows_tk(
    initial_dir: str,
    *,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """Windows：目录通过独立 Tk 子进程执行并共享超时预算。"""
    selected = run_tk_picker_subprocess(
        mode="directory",
        initial_dir=initial_dir,
        title=_DIALOG_TITLE,
        picker_label="directory picker",
        deadline=deadline,
        command_resolver=command_resolver,
    )
    return _normalize_selected(selected[0]) if selected else None


def _select_file_windows_tk(
    initial_dir: str,
    title: str,
    extensions: tuple[str, ...] = (),
    *,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """Windows：单文件选择通过独立 Tk 子进程执行。"""
    filetypes = [("Executable files", "*.exe"), ("All files", "*.*")]
    if extensions:
        filetypes = [("Supported files", tuple(f"*.{ext}" for ext in extensions))]
    selected = run_tk_picker_subprocess(
        mode="single_path",
        initial_dir=initial_dir,
        title=title,
        picker_label="file picker",
        filetypes=filetypes,
        deadline=deadline,
        command_resolver=command_resolver,
    )
    return _normalize_selected(selected[0]) if selected else None


def _select_directory_macos(
    initial_dir: str, *, deadline: DialogDeadline | None = None,
) -> str | None:
    """macOS：AppleScript choose folder（独立进程，可在工作线程调用）。"""
    script_with_default = (
        f'set defaultFolder to POSIX file "{applescript_literal(initial_dir)}"\n'
        f'set chosenFolder to choose folder with prompt "{applescript_literal(_DIALOG_TITLE)}" default location defaultFolder\n'
        "POSIX path of chosenFolder"
    )
    script_plain = (
        f'set chosenFolder to choose folder with prompt "{applescript_literal(_DIALOG_TITLE)}"\n'
        "POSIX path of chosenFolder"
    )
    stdout = run_osascript_dialog(
        (script_with_default, script_plain),
        picker_label="directory picker",
        deadline=deadline,
    )
    return _normalize_selected(stdout)


def _select_file_macos(
    initial_dir: str,
    title: str,
    extensions: tuple[str, ...] = (),
    *,
    deadline: DialogDeadline | None = None,
) -> str | None:
    """Open a native file picker on macOS."""
    choose = f"choose file with prompt {json.dumps(title, ensure_ascii=False)}"
    if extensions:
        choose += " of type {" + ", ".join(json.dumps(ext) for ext in extensions) + "}"
    script_with_default = (
        f"set defaultFolder to POSIX file {json.dumps(initial_dir, ensure_ascii=False)}\n"
        f"set chosenFile to {choose} default location defaultFolder\n"
        "POSIX path of chosenFile"
    )
    script_plain = f"set chosenFile to {choose}\nPOSIX path of chosenFile"
    stdout = run_osascript_dialog(
        (script_with_default, script_plain),
        picker_label="file picker",
        deadline=deadline,
    )
    return _normalize_selected(stdout)


def _try_zenity(initial_dir: str, *, deadline: DialogDeadline | None = None) -> str | None:
    completed = run_dialog_capture(
        [
            "zenity",
            "--file-selection",
            "--directory",
            f"--title={_DIALOG_TITLE}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        ],
        deadline=deadline,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="zenity failed"))


def _try_kdialog(initial_dir: str, *, deadline: DialogDeadline | None = None) -> str | None:
    completed = run_dialog_capture(
        ["kdialog", "--getexistingdirectory", initial_dir, "--title", _DIALOG_TITLE],
        deadline=deadline,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="kdialog failed"))


def _try_yad(initial_dir: str, *, deadline: DialogDeadline | None = None) -> str | None:
    completed = run_dialog_capture(
        [
            "yad",
            "--file",
            "--directory",
            f"--title={_DIALOG_TITLE}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        ],
        deadline=deadline,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="yad failed"))


def _try_zenity_file(
    initial_dir: str, title: str, patterns: str, *, deadline: DialogDeadline | None = None,
) -> str | None:
    completed = run_dialog_capture(
        [
            "zenity",
            "--file-selection",
            f"--title={title}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
            *([f"--file-filter={patterns}"] if patterns else []),
        ],
        deadline=deadline,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="zenity failed"))


def _try_kdialog_file(
    initial_dir: str, title: str, patterns: str, *, deadline: DialogDeadline | None = None,
) -> str | None:
    completed = run_dialog_capture(
        ["kdialog", "--getopenfilename", initial_dir, *([patterns] if patterns else []), "--title", title],
        deadline=deadline,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="kdialog failed"))


def _try_yad_file(
    initial_dir: str, title: str, patterns: str, *, deadline: DialogDeadline | None = None,
) -> str | None:
    completed = run_dialog_capture(
        [
            "yad",
            "--file",
            f"--title={title}",
            f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
            *([f"--file-filter={patterns}"] if patterns else []),
        ],
        deadline=deadline,
    )
    return _normalize_selected(decode_dialog_stdout(completed, failure_label="yad failed"))


class _TkPickerMode(Enum):
    DIRECTORY = "directory"
    FILE = "single_path"


def _run_tkinter_picker(
    initial_dir: str,
    title: str,
    *,
    mode: _TkPickerMode,
    patterns: str = "",
    picker_label: str = "tkinter subprocess",
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """通过 ``-m`` 子进程执行 Tk 选择框，兼容普通 Python 与冻结 exe。"""
    filetypes = [("Supported files", tuple(patterns.split()))] if patterns else None
    selected = run_tk_picker_subprocess(
        mode=mode.value,
        initial_dir=initial_dir,
        title=title,
        picker_label=picker_label,
        filetypes=filetypes,
        deadline=deadline,
        command_resolver=command_resolver,
    )
    return _normalize_selected(selected[0]) if selected else None


def _select_directory_linux(
    initial_dir: str,
    *,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """Linux：依次尝试 zenity / kdialog / yad / tkinter 子进程。"""
    return run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", lambda: _try_zenity(initial_dir, deadline=deadline)),
            ("kdialog", "kdialog", lambda: _try_kdialog(initial_dir, deadline=deadline)),
            ("yad", "yad", lambda: _try_yad(initial_dir, deadline=deadline)),
            # Ubuntu 桌面通常有 python3-tk；即使没有 zenity 也可弹窗
            (
                "tkinter",
                None,
                lambda: _run_tkinter_picker(
                    initial_dir,
                    _DIALOG_TITLE,
                    mode=_TkPickerMode.DIRECTORY,
                    picker_label="tkinter subprocess",
                    deadline=deadline,
                    command_resolver=command_resolver,
                ),
            ),
        ),
        picker_label="directory picker",
        fallback_hint="fallback to typing an absolute path in the UI",
        log=logger,
        log_prefix="[directory_picker] linux backend failed",
        which_fn=shutil.which,
        deadline=deadline,
    )


def _select_file_linux(
    initial_dir: str,
    title: str,
    extensions: tuple[str, ...] = (),
    *,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """Try Linux native file picker backends in order."""
    # GTK globs are case-sensitive and do not support character classes.
    globs = (f"*.{suffix}" for ext in extensions for suffix in (ext, ext.upper()))
    patterns = " ".join(dict.fromkeys(globs))
    return run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", lambda: _try_zenity_file(initial_dir, title, patterns, deadline=deadline)),
            ("kdialog", "kdialog", lambda: _try_kdialog_file(initial_dir, title, patterns, deadline=deadline)),
            ("yad", "yad", lambda: _try_yad_file(initial_dir, title, patterns, deadline=deadline)),
            (
                "tkinter",
                None,
                lambda: _run_tkinter_picker(
                    initial_dir,
                    title,
                    mode=_TkPickerMode.FILE,
                    patterns=patterns,
                    picker_label="tkinter subprocess",
                    deadline=deadline,
                    command_resolver=command_resolver,
                ),
            ),
        ),
        picker_label="file picker",
        fallback_hint="fallback to typing an absolute path in the UI",
        log=logger,
        log_prefix="[directory_picker] linux file backend failed",
        which_fn=shutil.which,
        deadline=deadline,
    )


def select_directory_native(
    *,
    initial_dir: str | None = None,
    timeout_seconds: float = NATIVE_PICKER_BUDGET_SECONDS,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """打开本机系统文件夹对话框，返回选中目录的绝对路径。

    - Windows：独立 Tk 子进程
    - macOS：osascript
    - Linux：zenity / kdialog / yad / tkinter 子进程
    - 其它平台或工具缺失：抛 ``RuntimeError``，前端回落手填绝对路径

    用户取消时返回 ``None``。
    """
    start_dir = _resolve_initial_dir(initial_dir)
    deadline = DialogDeadline(timeout_seconds)

    if sys.platform == "win32":
        return _select_directory_windows_tk(
            start_dir, deadline=deadline, command_resolver=command_resolver,
        )
    if sys.platform == "darwin":
        return _select_directory_macos(start_dir, deadline=deadline)
    if sys.platform.startswith("linux"):
        return _select_directory_linux(
            start_dir, deadline=deadline, command_resolver=command_resolver,
        )

    raise RuntimeError(
        f"directory picker unavailable on platform {sys.platform!r}; "
        "fallback to typing an absolute path in the UI"
    )


def select_file_native(
    *,
    initial_dir: str | None = None,
    title: str | None = None,
    extensions: tuple[str, ...] = (),
    timeout_seconds: float | None = None,
    command_resolver: CommandResolver | None = None,
) -> str | None:
    """Open a native file picker and return the selected absolute path.

    Extensions are normalized suffixes without dots. The caller validates
    the selection, including any domain-specific executable checks.
    """
    start_dir = _resolve_initial_dir(initial_dir)
    dialog_title = title.strip() if isinstance(title, str) and title.strip() else _FILE_DIALOG_TITLE
    deadline = DialogDeadline(timeout_seconds) if timeout_seconds is not None else None

    if sys.platform == "win32":
        return _select_file_windows_tk(
            start_dir,
            dialog_title,
            extensions,
            deadline=deadline,
            command_resolver=command_resolver,
        )
    if sys.platform == "darwin":
        return _select_file_macos(start_dir, dialog_title, extensions, deadline=deadline)
    if sys.platform.startswith("linux"):
        return _select_file_linux(
            start_dir,
            dialog_title,
            extensions,
            deadline=deadline,
            command_resolver=command_resolver,
        )

    raise RuntimeError(
        f"file picker unavailable on platform {sys.platform!r}; "
        "fallback to typing an absolute path in the UI"
    )
