# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared subprocess capture for native file and directory dialogs."""

from __future__ import annotations

import logging
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from typing import Any, TypeVar

_T = TypeVar("_T")


def run_dialog_capture(
    command: list[str],
    *,
    timeout: float = 600.0,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a dialog helper and decode its path output as UTF-8.

    The helpers (osascript, zenity, kdialog, yad, tkinter children) emit UTF-8
    regardless of the interpreter's text mode. Decode explicitly so a
    non-UTF-8 locale cannot raise inside the reader thread and silently turn a
    selection into empty stdout.
    """
    return subprocess.run(  # noqa: S603
        command,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


def decode_dialog_stdout(completed: subprocess.CompletedProcess[str], *, failure_label: str) -> str | None:
    """Return dialog stdout when returncode is 0, None on cancel (1), else raise."""
    if completed.returncode == 1:
        return None
    if completed.returncode != 0:
        stderr = (completed.stderr or "").strip()
        raise RuntimeError(stderr or failure_label)
    return completed.stdout or ""


def run_tk_dialog(*, picker_label: str, ask_fn: Callable[[Any, Any], _T]) -> _T:
    """Create a withdrawn topmost Tk root, invoke ask_fn(root, filedialog), destroy."""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"{picker_label} unavailable: {exc}") from exc

    try:
        with suppress(Exception):
            root.attributes("-topmost", True)
        with suppress(Exception):
            root.lift()
            root.focus_force()
        return ask_fn(root, filedialog)
    finally:
        with suppress(Exception):
            root.destroy()


def run_osascript_dialog(
    scripts: Sequence[str | tuple[str, Sequence[str]]], *, picker_label: str,
    capture_fn: Callable[..., subprocess.CompletedProcess[str]] = run_dialog_capture,
) -> str | None:
    """Try AppleScript candidates in order and return None when canceled."""
    total = len(scripts)
    for index, candidate in enumerate(scripts):
        if isinstance(candidate, tuple):
            script, args = candidate
            argv = ["osascript", "-e", script, "--", *args]
        else:
            argv = ["osascript", "-e", candidate]
        try:
            completed = capture_fn(argv)
        except FileNotFoundError as exc:
            raise RuntimeError(f"{picker_label} unavailable: osascript not found") from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"{picker_label} timed out") from exc

        if completed.returncode == 0:
            return completed.stdout or ""
        stderr = (completed.stderr or "").strip()
        if "User canceled" in stderr or "-128" in stderr:
            return None
        if index + 1 < total:
            continue
        raise RuntimeError(f"{picker_label} unavailable: {stderr or 'osascript failed'}")
    return None


def run_linux_dialog_backends(
    *, candidates: Sequence[tuple[str, str | None, Callable[[], _T]]], picker_label: str, fallback_hint: str,
    log: logging.Logger, log_prefix: str, which_fn: Callable[[str], str | None] = shutil.which,
) -> _T:
    """Run the first available Linux dialog backend, logging non-timeout failures."""
    backends: list[tuple[str, Callable[[], _T]]] = [
        (name, invoke)
        for name, binary, invoke in candidates
        if binary is None or which_fn(binary)
    ]
    errors: list[str] = []
    for name, invoke in backends:
        try:
            return invoke()
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"{picker_label} timed out") from exc
        except Exception as exc:  # noqa: BLE001
            msg = f"{name}: {exc}"
            log.warning("%s: %s", log_prefix, msg)
            errors.append(msg)

    detail = "; ".join(errors) if errors else "no backend available"
    raise RuntimeError(f"{picker_label} unavailable on Linux: {detail}; {fallback_hint}")
