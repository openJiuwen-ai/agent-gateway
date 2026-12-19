# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests confining @file inline references strictly inside working_dir."""

from __future__ import annotations

import ast
import logging
import os
import re
from dataclasses import dataclass
from html import escape
from pathlib import Path

_HANDLER_PY = (
    Path(__file__).resolve().parents[1]
    / "agent_gateway"
    / "message_handler"
    / "message_handler.py"
)


@dataclass
class _FakeInlineResult:
    text: str | None
    file_type: str = "text"
    truncated: bool = False
    original_size: int = 0
    reason: str = ""


def _load_resolve_at_file_references():
    src = _HANDLER_PY.read_text(encoding="utf-8")
    tree = ast.parse(src)
    cls_node = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MessageHandler"
    )
    wanted_methods = {"_is_absolute_reference_path", "resolve_at_file_references"}
    methods = [
        n
        for n in cls_node.body
        if isinstance(n, ast.FunctionDef) and n.name in wanted_methods
    ]
    assert len(methods) == 2
    mini_cls = ast.ClassDef(
        name="MessageHandler",
        bases=[],
        keywords=[],
        body=methods,
        decorator_list=[],
        type_params=[],
    )
    pattern_assign = next(
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_AT_FILE_REFERENCE_PATTERN" for t in n.targets)
    )
    limit_assign = next(
        n
        for n in tree.body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "_DEFAULT_INLINE_FILE_SIZE_LIMIT" for t in n.targets)
    )

    def fake_read_inline_file(path: Path, limit: int) -> _FakeInlineResult:
        txt = path.read_text(encoding="utf-8")
        return _FakeInlineResult(text=txt, original_size=len(txt))

    ns = {
        "os": os,
        "re": re,
        "Path": Path,
        "escape": escape,
        "DEFAULT_TOTAL_INLINE_BYTES": 256 * 1024,
        "logger": logging.getLogger("test_at_file_ref"),
        "read_inline_file": fake_read_inline_file,
        "file_reference": lambda p, t, r: f"[ref:{p}:{r}]",
    }
    mod = ast.Module(body=[limit_assign, pattern_assign, mini_cls], type_ignores=[])
    ast.fix_missing_locations(mod)
    exec(compile(mod, str(_HANDLER_PY), "exec"), ns)
    return ns["MessageHandler"]


def test_at_file_reference_blocks_escape_outside_workspace(tmp_path: Path) -> None:
    mh = _load_resolve_at_file_references()
    ws = tmp_path / "workspace"
    ws.mkdir()
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("TOP_SECRET_CREDENTIAL", encoding="utf-8")
    inside = ws / "notes.txt"
    inside.write_text("SAFE_WORKSPACE_CONTENT", encoding="utf-8")

    # Traversal outside workspace must NOT inline outside_secret.txt
    out_traversal = mh.resolve_at_file_references("read @../outside_secret.txt", cwd=str(ws))
    assert "TOP_SECRET_CREDENTIAL" not in out_traversal
    assert "@../outside_secret.txt" in out_traversal

    # Absolute path outside workspace must NOT inline outside_secret.txt
    out_abs = mh.resolve_at_file_references(f'read @"{secret}"', cwd=str(ws))
    assert "TOP_SECRET_CREDENTIAL" not in out_abs

    # Legitimate file inside workspace MUST still inline
    out_ok = mh.resolve_at_file_references("read @notes.txt", cwd=str(ws))
    assert "SAFE_WORKSPACE_CONTENT" in out_ok
    assert "<file-content" in out_ok
