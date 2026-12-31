# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""浏览器 / Web 通道使用的本机文件选择器（非 pywebview）。

对齐 ``directory_picker.py``：
- Windows：独立 Tk 子进程（经 ``-m`` 模块入口，兼容冻结 exe）
- macOS：osascript（独立进程）
- Linux：zenity → kdialog → yad → tkinter 子进程
- 均不可用时抛出 ``RuntimeError``

对话框过滤器故意省略黑名单扩展名（与浏览器 accept= / 桌面端白名单一致），
选中后仍通过 ``describe_local_file`` 做二次校验。
"""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import shutil
import sys
import threading
from collections.abc import Callable, MutableMapping, Sequence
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
from agent_gateway.common.attachment_safety import FORBIDDEN_DOCUMENT_EXTENSIONS

logger = logging.getLogger(__name__)

_DIALOG_TITLE = "选择文件"
# Persist last successful picker directory under the user workspace so the next
# open starts where the user left off (desktop + path.select_files share this).
_LAST_DIR_FILENAME = "last_file_picker_dir.txt"
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".jfif"})
# Used only when mimetypes.guess_type has no useful result. Python 3.11's table
# has no .webp, and Windows 10 often has no registry Content Type for it.
_IMAGE_MIME_BY_EXTENSION = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024
# 上传黑名单与 ``common.attachment_safety`` 共用同一份，避免两处各自维护后漂移。
# Keep in sync with InputArea ATTACHMENT_ACCEPT / desktop ATTACHMENT_DIALOG_EXTENSIONS.
# Intentionally omits FORBIDDEN_DOCUMENT_EXTENSIONS (no *.* either).
ATTACHMENT_DIALOG_EXTENSIONS: tuple[str, ...] = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".svg",
    ".ico",
    ".jfif",
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".rtf",
    ".odt",
    ".ods",
    ".odp",
    ".json",
    ".xml",
    ".yaml",
    ".yml",
    ".html",
    ".htm",
    ".css",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".py",
    ".java",
    ".c",
    ".cpp",
    ".h",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".sql",
    ".ipynb",
    ".toml",
    ".ini",
    ".log",
    ".zip",
    ".rar",
    ".7z",
    ".tar",
    ".gz",
    ".mp3",
    ".wav",
    ".flac",
    ".aac",
    ".ogg",
    ".m4a",
    ".wma",
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".webm",
    ".wmv",
    ".flv",
)

CommandResolver = Callable[[Sequence[str], MutableMapping[str, str]], list[str]]


def _last_dir_state_path() -> Path:
    try:
        from agent_gateway.common.paths import get_user_workspace_dir

        base = get_user_workspace_dir()
    except Exception:  # noqa: BLE001
        base = Path.home() / ".jiuwenswarm"
    return base / _LAST_DIR_FILENAME


def _state_path(state_path: str | Path | None) -> Path:
    if state_path is not None:
        return Path(state_path)
    return _last_dir_state_path()


def get_last_file_picker_dir(*, state_path: str | Path | None = None) -> str | None:
    """Return the last remembered picker directory if it still exists."""
    try:
        raw = _state_path(state_path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_dir():
        return None
    try:
        return str(candidate.resolve())
    except Exception:  # noqa: BLE001
        return str(candidate)


def remember_file_picker_dir(
    path: str | Path | None, *, state_path: str | Path | None = None,
) -> None:
    """Remember a directory (or the parent of a selected file) for the next open."""
    if path is None:
        return
    try:
        candidate = Path(path).expanduser()
        directory = candidate if candidate.is_dir() else candidate.parent
        if not directory.is_dir():
            return
        try:
            stored = str(directory.resolve())
        except Exception:  # noqa: BLE001
            stored = str(directory)
        target = _state_path(state_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(stored + "\n", encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.debug(
            "[file_picker] failed to remember directory: error_type=%s",
            type(exc).__name__,
        )


def resolve_file_picker_initial_dir(
    initial_dir: str | None = None, *, state_path: str | Path | None = None,
) -> str:
    """Resolve dialog start directory: explicit → last remembered → home."""
    for raw in (initial_dir, get_last_file_picker_dir(state_path=state_path)):
        if not raw:
            continue
        candidate = Path(raw).expanduser()
        if candidate.is_dir():
            try:
                return str(candidate.resolve())
            except Exception:  # noqa: BLE001
                return str(candidate)
    return str(Path.home())


def _normalize_selected_path(selected: str | None) -> str | None:
    if not selected:
        return None
    path = Path(str(selected).strip().strip('"')).expanduser()
    if not str(path):
        return None
    try:
        return str(path.resolve())
    except Exception:  # noqa: BLE001
        return str(path)


def _normalize_selected_paths(raw_paths: list[str] | tuple[str, ...] | str | None) -> list[str]:
    if raw_paths is None:
        return []
    if isinstance(raw_paths, str):
        candidates = [raw_paths]
    else:
        candidates = list(raw_paths)
    results: list[str] = []
    for item in candidates:
        normalized = _normalize_selected_path(item)
        if normalized:
            results.append(normalized)
    return results


def _nonempty_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.strip()]


def _selected_paths_from_stdout(stdout: str | None) -> list[str] | None:
    """对话框 stdout → 归一化后的绝对路径列表；取消（``None``）保持 ``None``。"""
    if stdout is None:
        return None
    paths = _normalize_selected_paths(_nonempty_lines(stdout))
    return paths or None


def _tk_filetypes() -> list[tuple[str, str]]:
    patterns = " ".join(f"*{ext}" for ext in ATTACHMENT_DIALOG_EXTENSIONS)
    return [("Allowed files", patterns)]


def attachment_mime_type(filename: str) -> str:
    """先用 mimetypes.guess_type，没有有效结果时再用已知图片扩展名补齐。"""
    guessed = mimetypes.guess_type(filename)[0]
    if isinstance(guessed, str):
        guessed = guessed.split(";", 1)[0].strip().lower()
    else:
        guessed = ""
    if guessed and guessed != "application/octet-stream":
        return guessed
    mapped = _IMAGE_MIME_BY_EXTENSION.get(Path(filename).suffix.lower())
    if mapped:
        return mapped
    return guessed or "application/octet-stream"


def _describe_metadata(raw_path: str | Path) -> tuple[dict[str, Any], int] | None:
    """Build metadata without reading image bytes; return item and byte size."""
    try:
        path = Path(raw_path).expanduser().resolve()
    except Exception:  # noqa: BLE001
        path = Path(raw_path).expanduser()

    if not path.is_file():
        logger.warning("[file_picker] selected path is not a regular file")
        return None
    try:
        size = path.stat().st_size
    except OSError as exc:
        logger.warning("[file_picker] failed to stat selected file: %s", type(exc).__name__)
        return None

    filename = path.name
    ext = path.suffix.lower()
    item: dict[str, Any] = {
        "path": str(path),
        "filename": filename,
        "size": size,
        "mime_type": attachment_mime_type(filename),
        "kind": "image" if ext in IMAGE_EXTENSIONS else "document",
    }
    if item["kind"] == "image" and size > MAX_IMAGE_BYTES:
        item["error"] = "image_too_large"
    elif item["kind"] == "document" and ext in FORBIDDEN_DOCUMENT_EXTENSIONS:
        item["error"] = "forbidden"
    return item, size


def _wire_item_bytes(item: dict[str, Any], *, first: bool) -> int:
    size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
    return size + (0 if first else 2)


def _read_image_base64(item: dict[str, Any]) -> None:
    try:
        item["base64"] = base64.b64encode(
            Path(str(item["path"])).read_bytes()
        ).decode("ascii")
    except OSError:
        item["error"] = "read_failed"


class PickerBudgetExceededError(RuntimeError):
    """Raised when selected-file metadata alone exceeds the wire budget."""


class PickerUnexpectedSelectionError(RuntimeError):
    """Raised when a single-selection dialog returns multiple paths."""


def describe_local_file(raw_path: str | Path) -> dict[str, Any] | None:
    """Describe one selected file with the original per-file error markers."""
    built = _describe_metadata(raw_path)
    if built is None:
        return None
    item, _size = built
    if item["kind"] == "image" and "error" not in item:
        _read_image_base64(item)
    return item


def describe_local_files(
    paths: list[str], *, budget_bytes: int | None = None
) -> list[dict[str, Any]]:
    """Describe selected files; budget_bytes=None keeps the original unbounded behavior.

    When a budget is supplied, image base64 length is estimated before reading
    bytes. Images exceeding either MAX_IMAGE_BYTES or the remaining budget carry
    ``image_too_large``; metadata alone exceeding the budget fails closed.
    """
    if budget_bytes is None:
        results: list[dict[str, Any]] = []
        for raw in paths:
            item = describe_local_file(raw)
            if item is not None:
                results.append(item)
        return results

    envelope_bytes = len(
        json.dumps({"files": [], "cancelled": False}, ensure_ascii=False).encode("utf-8")
    )
    items_bytes = 0
    results = []
    for raw in paths:
        built = _describe_metadata(raw)
        if built is None:
            continue
        item, size = built
        if item["kind"] == "image" and "error" not in item:
            encoded_size = 4 * ((size + 2) // 3)
            estimate = _wire_item_bytes(
                {**item, "base64": ""}, first=not results
            ) + encoded_size
            if envelope_bytes + items_bytes + estimate <= budget_bytes:
                _read_image_base64(item)
            else:
                item["error"] = "image_too_large"
        item_bytes = _wire_item_bytes(item, first=not results)
        if envelope_bytes + items_bytes + item_bytes > budget_bytes:
            raise PickerBudgetExceededError("picker metadata exceeds transfer budget")
        items_bytes += item_bytes
        results.append(item)
    return results


def _select_files_windows_tk(
    *,
    initial_dir: str,
    allow_multiple: bool,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
    picker_label: str = "file picker",
) -> list[str] | None:
    selected = run_tk_picker_subprocess(
        mode="attachments",
        initial_dir=initial_dir,
        title=_DIALOG_TITLE,
        picker_label=picker_label,
        allow_multiple=allow_multiple,
        filetypes=_tk_filetypes(),
        deadline=deadline,
        command_resolver=command_resolver,
    )
    if not selected:
        return None
    paths = _normalize_selected_paths(selected)
    return paths or None


def _select_files_macos(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    multi = " with multiple selections allowed" if allow_multiple else ""
    # Handle both single alias and list return values from `choose file`.
    body = (
        "set posixList to {}\n"
        "if class of chosen is list then\n"
        "repeat with f in chosen\n"
        "set end of posixList to POSIX path of f\n"
        "end repeat\n"
        "else\n"
        "set end of posixList to POSIX path of chosen\n"
        "end if\n"
        "set AppleScript's text item delimiters to linefeed\n"
        "return posixList as text"
    )
    script_with_default = (
        f'set defaultFolder to POSIX file "{applescript_literal(initial_dir)}"\n'
        f'set chosen to choose file with prompt "{applescript_literal(_DIALOG_TITLE)}" '
        f"default location defaultFolder{multi}\n"
        f"{body}"
    )
    script_plain = (
        f'set chosen to choose file with prompt "{applescript_literal(_DIALOG_TITLE)}"{multi}\n'
        f"{body}"
    )

    stdout = run_osascript_dialog(
        (script_with_default, script_plain), picker_label="file picker", deadline=deadline,
    )
    return _selected_paths_from_stdout(stdout)


def _zenity_file_filter() -> str:
    patterns = " ".join(f"*{ext}" for ext in ATTACHMENT_DIALOG_EXTENSIONS)
    return f"Allowed files | {patterns}"


def _linux_files_command(
    program: str,
    select_flag: str,
    *,
    initial_dir: str,
    multiple_args: tuple[str, ...] = (),
) -> list[str]:
    """zenity / yad 共用的文件选择参数：标题、起始目录与过滤器形态一致。"""
    command = [
        program,
        select_flag,
        f"--title={_DIALOG_TITLE}",
        f"--filename={initial_dir.rstrip(os.sep) + os.sep}",
        f"--file-filter={_zenity_file_filter()}",
    ]
    command.extend(multiple_args)
    return command


def _try_zenity_files(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    command = _linux_files_command(
        "zenity",
        "--file-selection",
        initial_dir=initial_dir,
        multiple_args=("--multiple", "--separator=\n") if allow_multiple else (),
    )
    completed = run_dialog_capture(command, deadline=deadline)
    return _selected_paths_from_stdout(
        decode_dialog_stdout(completed, failure_label="zenity failed")
    )


def _try_kdialog_files(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    command = ["kdialog", "--getopenfilename", initial_dir, "--title", _DIALOG_TITLE]
    if allow_multiple:
        command.append("--multiple")
    # Filter string: '*.txt *.md|Allowed files'
    patterns = " ".join(f"*{ext}" for ext in ATTACHMENT_DIALOG_EXTENSIONS)
    command.append(f"{patterns}|Allowed files")
    completed = run_dialog_capture(command, deadline=deadline)
    stdout = decode_dialog_stdout(completed, failure_label="kdialog failed")
    if stdout is None:
        return None
    # kdialog --multiple separates with spaces that may break paths; prefer newline if present.
    raw = stdout.strip()
    if "\n" in raw:
        candidates = raw.splitlines()
    else:
        candidates = [raw] if raw else []
    paths = _normalize_selected_paths(candidates)
    return paths or None


def _try_yad_files(
    *, initial_dir: str, allow_multiple: bool, deadline: DialogDeadline | None = None,
) -> list[str] | None:
    command = _linux_files_command(
        "yad",
        "--file",
        initial_dir=initial_dir,
        multiple_args=("--multiple",) if allow_multiple else (),
    )
    completed = run_dialog_capture(command, deadline=deadline)
    stdout = decode_dialog_stdout(completed, failure_label="yad failed")
    if stdout is None:
        return None
    lines = _nonempty_lines(stdout)
    # yad may separate with |
    if len(lines) == 1 and "|" in lines[0]:
        lines = [part for part in lines[0].split("|") if part.strip()]
    paths = _normalize_selected_paths(lines)
    return paths or None


def _try_tkinter_subprocess_files(
    *,
    initial_dir: str,
    allow_multiple: bool,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> list[str] | None:
    return _select_files_windows_tk(
        initial_dir=initial_dir,
        allow_multiple=allow_multiple,
        deadline=deadline,
        command_resolver=command_resolver,
        picker_label="tkinter subprocess",
    )


def _select_files_linux(
    *,
    initial_dir: str,
    allow_multiple: bool,
    deadline: DialogDeadline | None = None,
    command_resolver: CommandResolver | None = None,
) -> list[str] | None:
    return run_linux_dialog_backends(
        candidates=(
            ("zenity", "zenity", lambda: _try_zenity_files(initial_dir=initial_dir, allow_multiple=allow_multiple, deadline=deadline)),
            (
                "kdialog",
                "kdialog",
                lambda: _try_kdialog_files(initial_dir=initial_dir, allow_multiple=allow_multiple, deadline=deadline),
            ),
            ("yad", "yad", lambda: _try_yad_files(initial_dir=initial_dir, allow_multiple=allow_multiple, deadline=deadline)),
            (
                "tkinter",
                None,
                lambda: _try_tkinter_subprocess_files(
                    initial_dir=initial_dir,
                    allow_multiple=allow_multiple,
                    deadline=deadline,
                    command_resolver=command_resolver,
                ),
            ),
        ),
        picker_label="file picker",
        fallback_hint="fallback to HTML file input",
        log=logger,
        log_prefix="[file_picker] linux backend failed",
        which_fn=shutil.which,
        deadline=deadline,
    )


def select_files_native(
    *,
    allow_multiple: bool = True,
    initial_dir: str | None = None,
    timeout_seconds: float = NATIVE_PICKER_BUDGET_SECONDS,
    command_resolver: CommandResolver | None = None,
    state_path: str | Path | None = None,
) -> list[str] | None:
    """打开本机系统文件对话框，返回选中文件的绝对路径列表。

    用户取消时返回 ``None``。
    """
    start_dir = resolve_file_picker_initial_dir(initial_dir, state_path=state_path)
    deadline = DialogDeadline(timeout_seconds)

    if sys.platform == "win32":
        return _select_files_windows_tk(
            initial_dir=start_dir,
            allow_multiple=allow_multiple,
            deadline=deadline,
            command_resolver=command_resolver,
        )
    if sys.platform == "darwin":
        return _select_files_macos(
            initial_dir=start_dir, allow_multiple=allow_multiple, deadline=deadline,
        )
    if sys.platform.startswith("linux"):
        return _select_files_linux(
            initial_dir=start_dir,
            allow_multiple=allow_multiple,
            deadline=deadline,
            command_resolver=command_resolver,
        )

    raise RuntimeError(
        f"file picker unavailable on platform {sys.platform!r}; "
        "fallback to HTML file input"
    )


def select_and_describe_files(
    *,
    allow_multiple: bool = True,
    initial_dir: str | None = None,
    timeout_seconds: float = NATIVE_PICKER_BUDGET_SECONDS,
    command_resolver: CommandResolver | None = None,
    state_path: str | Path | None = None,
    budget_bytes: int | None = None,
    cancelled: threading.Event | None = None,
) -> list[dict[str, Any]] | None:
    """弹窗选文件并返回前端可用的元数据列表；取消返回 ``None``。"""
    def is_cancelled() -> bool:
        return cancelled is not None and cancelled.is_set()

    if is_cancelled():
        return None
    selected = select_files_native(
        allow_multiple=allow_multiple,
        initial_dir=initial_dir,
        timeout_seconds=timeout_seconds,
        command_resolver=command_resolver,
        state_path=state_path,
    )
    if selected is None or is_cancelled():
        return None
    if not allow_multiple and len(selected) > 1:
        raise PickerUnexpectedSelectionError("native picker returned multiple paths")
    if selected:
        if is_cancelled():
            return None
        remember_file_picker_dir(selected[0], state_path=state_path)
    if is_cancelled():
        return None
    return describe_local_files(selected, budget_bytes=budget_bytes)
