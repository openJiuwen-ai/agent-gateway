# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Shared subprocess capture for native file and directory dialogs."""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from typing import TypeVar

from agent_gateway.channel_manager.web.tk_dialog import REQUEST_ENV_KEY

_T = TypeVar("_T")

# 原生选择器（目录/附件）的总预算；与 Gateway 590s、Web 600s 形成递减梯度。
NATIVE_PICKER_BUDGET_SECONDS = 560.0
DEFAULT_DIALOG_TIMEOUT_SECONDS = 600.0


class NativePickerTimeoutError(RuntimeError):
    """Native dialog backend exceeded its internal execution deadline."""


class DialogDeadline:
    """Single execution deadline shared by all candidate dialog backends."""

    def __init__(self, timeout_seconds: float = NATIVE_PICKER_BUDGET_SECONDS):
        self._expires_at = time.monotonic() + timeout_seconds

    def remaining(self) -> float:
        return self._expires_at - time.monotonic()


def _effective_timeout(timeout: float, deadline: DialogDeadline | None) -> float:
    if deadline is None:
        return timeout
    remaining = deadline.remaining()
    if remaining <= 0:
        raise NativePickerTimeoutError("native dialog timed out")
    return min(timeout, remaining)


def run_dialog_capture(
    command: list[str],
    *,
    timeout: float = DEFAULT_DIALOG_TIMEOUT_SECONDS,
    env: Mapping[str, str] | None = None,
    creationflags: int = 0,
    deadline: DialogDeadline | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a dialog helper and decode its path output as UTF-8.

    The helpers (osascript, zenity, kdialog, yad, tkinter children) emit UTF-8
    regardless of the interpreter's text mode. Decode explicitly so a
    non-UTF-8 locale cannot raise inside the reader thread and silently turn a
    selection into empty stdout.
    """
    extra_kwargs: dict[str, int] = {"creationflags": creationflags} if creationflags else {}
    try:
        return subprocess.run(  # noqa: S603
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_effective_timeout(timeout, deadline),
            env=env,
            **extra_kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        raise NativePickerTimeoutError("native dialog timed out") from exc


def decode_dialog_stdout(completed: subprocess.CompletedProcess[str], *, failure_label: str) -> str | None:
    """Return dialog stdout when returncode is 0, None on cancel (1), else raise."""
    if completed.returncode == 1:
        return None
    if completed.returncode != 0:
        raise RuntimeError(f"{failure_label} (exit code {completed.returncode})")
    return completed.stdout or ""


def run_tk_picker_subprocess(
    *,
    mode: str,
    initial_dir: str,
    title: str,
    picker_label: str,
    allow_multiple: bool = False,
    filetypes: Sequence[tuple[str, str]] | None = None,
    deadline: DialogDeadline | None = None,
    command_resolver: Callable[[Sequence[str], MutableMapping[str, str]], list[str]] | None = None,
) -> list[str] | None:
    """Run a Tk picker in a child process under the shared dialog deadline."""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env[REQUEST_ENV_KEY] = json.dumps(
        {
            "mode": mode,
            "initial_dir": initial_dir,
            "title": title,
            "allow_multiple": allow_multiple,
            "filetypes": [list(item) for item in (filetypes or ())],
        },
        ensure_ascii=False,
    )
    command = [sys.executable, "-m", "agent_gateway.channel_manager.web.tk_dialog"]
    if command_resolver is not None:
        command = command_resolver(command, env)
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if sys.platform == "win32" else 0
    )
    completed = run_dialog_capture(
        command, env=env, creationflags=creationflags, deadline=deadline,
    )
    if completed.returncode != 0:
        raise RuntimeError(f"{picker_label} unavailable (exit code {completed.returncode})")
    try:
        data = json.loads(completed.stdout or "")
        paths = data["paths"]
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(f"{picker_label} returned invalid picker output") from exc
    if not isinstance(paths, list) or not all(isinstance(item, str) for item in paths):
        raise RuntimeError(f"{picker_label} returned invalid picker output")
    return paths or None


def applescript_literal(text: str) -> str:
    """Escape backslashes and double quotes for an AppleScript string literal."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def run_osascript_dialog(
    scripts: Sequence[str], *, picker_label: str,
    capture_fn: Callable[..., subprocess.CompletedProcess[str]] = run_dialog_capture,
    deadline: DialogDeadline | None = None,
) -> str | None:
    """Try AppleScript candidates in order and return None when canceled."""
    total = len(scripts)
    for index, script in enumerate(scripts):
        if deadline is not None and deadline.remaining() <= 0:
            raise NativePickerTimeoutError("native dialog timed out")
        try:
            completed = capture_fn(["osascript", "-e", script], deadline=deadline)
        except FileNotFoundError as exc:
            raise RuntimeError(f"{picker_label} unavailable: osascript not found") from exc

        if completed.returncode == 0:
            return completed.stdout or ""
        stderr = (completed.stderr or "").strip()
        if "User canceled" in stderr or "-128" in stderr:
            return None
        if index + 1 < total:
            continue
        raise RuntimeError(f"{picker_label} unavailable (exit code {completed.returncode})")
    return None


def run_linux_dialog_backends(
    *, candidates: Sequence[tuple[str, str | None, Callable[[], _T]]], picker_label: str, fallback_hint: str,
    log: logging.Logger, log_prefix: str, which_fn: Callable[[str], str | None] = shutil.which,
    deadline: DialogDeadline | None = None,
) -> _T:
    """Run the first available Linux dialog backend, logging non-timeout failures."""
    backends: list[tuple[str, Callable[[], _T]]] = [
        (name, invoke)
        for name, binary, invoke in candidates
        if binary is None or which_fn(binary)
    ]
    errors: list[str] = []
    for name, invoke in backends:
        if deadline is not None and deadline.remaining() <= 0:
            raise NativePickerTimeoutError("native dialog timed out")
        try:
            return invoke()
        except NativePickerTimeoutError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "%s: backend=%s error_type=%s",
                log_prefix, name, type(exc).__name__,
            )
            errors.append(f"{name} ({type(exc).__name__})")

    detail = "; ".join(errors) if errors else "no backend available"
    raise RuntimeError(f"{picker_label} unavailable on Linux: {detail}; {fallback_hint}")
