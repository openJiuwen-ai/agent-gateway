# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests confining @file inline references strictly inside workspace boundaries."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from agent_gateway.message_handler import inline_attachments
from agent_gateway.message_handler.message_handler import MessageHandler


def test_at_file_reference_blocks_escape_outside_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    secret = tmp_path / "outside_secret.txt"
    secret.write_text("TOP_SECRET_CREDENTIAL", encoding="utf-8")
    inside = ws / "notes.txt"
    inside.write_text("SAFE_WORKSPACE_CONTENT", encoding="utf-8")

    # Traversal outside workspace must NOT inline outside_secret.txt
    out_traversal = MessageHandler.resolve_at_file_references(
        "read @../outside_secret.txt", cwd=str(ws)
    )
    assert "TOP_SECRET_CREDENTIAL" not in out_traversal
    assert "@../outside_secret.txt" in out_traversal

    # Absolute path outside workspace must NOT inline outside_secret.txt
    out_abs = MessageHandler.resolve_at_file_references(
        f'read @"{secret}"', cwd=str(ws)
    )
    assert "TOP_SECRET_CREDENTIAL" not in out_abs

    # Legitimate file inside workspace MUST still inline
    out_ok = MessageHandler.resolve_at_file_references("read @notes.txt", cwd=str(ws))
    assert "SAFE_WORKSPACE_CONTENT" in out_ok
    assert "<file-content" in out_ok


def test_unresolvable_cwd_fails_closed(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("SHOULD_NOT_LEAK", encoding="utf-8")

    # Embedded NUL byte triggers ValueError in Path.resolve(); must fail closed
    out = MessageHandler.resolve_at_file_references(
        f'read @"{secret}"', cwd="invalid\x00cwd"
    )
    assert "SHOULD_NOT_LEAK" not in out
    assert f'@"{secret}"' in out


def test_filesystem_root_cwd_fails_closed(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("ROOT_BYPASS_SECRET", encoding="utf-8")
    fs_root = Path(tmp_path.anchor)

    out = MessageHandler.resolve_at_file_references(
        f'read @"{secret}"', cwd=str(fs_root)
    )
    assert "ROOT_BYPASS_SECRET" not in out
    assert f'@"{secret}"' in out


def test_allowed_roots_rejects_untrusted_client_cwd(tmp_path: Path) -> None:
    trusted = tmp_path / "trusted"
    trusted.mkdir()
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir()
    secret = untrusted / "secret.txt"
    secret.write_text("UNTRUSTED_DIR_SECRET", encoding="utf-8")
    safe = trusted / "safe.txt"
    safe.write_text("TRUSTED_OK", encoding="utf-8")

    out_blocked = MessageHandler.resolve_at_file_references(
        "read @secret.txt",
        cwd=str(untrusted),
        allowed_roots=[trusted],
    )
    assert "UNTRUSTED_DIR_SECRET" not in out_blocked
    assert "@secret.txt" in out_blocked

    out_ok = MessageHandler.resolve_at_file_references(
        "read @safe.txt",
        cwd=str(trusted),
        allowed_roots=[trusted],
    )
    assert "TRUSTED_OK" in out_ok


def test_structured_attachments_allow_explicit_upload_while_blocking_other_external_refs(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    attached = upload_dir / "report.txt"
    attached.write_text("ATTACHED_CONTENT", encoding="utf-8")
    sibling_secret = upload_dir / "other_user_secret.txt"
    sibling_secret.write_text("OTHER_USER_SECRET", encoding="utf-8")

    result = MessageHandler._resolve_structured_attachments(
        f'review and also read @"{sibling_secret}"',
        [{"path": str(attached), "type": "file"}],
        cwd=str(ws),
    )

    assert "ATTACHED_CONTENT" in result
    assert "OTHER_USER_SECRET" not in result
    assert f'@"{sibling_secret}"' in result


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks are required")
def test_symlink_outside_workspace_and_toctou_swap_are_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("OUTSIDE_SYMLINK_SECRET", encoding="utf-8")

    # Static symlink pointing outside workspace is rejected by boundary check
    escaping_link = ws / "escape.txt"
    escaping_link.symlink_to(outside)
    out_static = MessageHandler.resolve_at_file_references(
        "read @escape.txt", cwd=str(ws)
    )
    assert "OUTSIDE_SYMLINK_SECRET" not in out_static
    assert "@escape.txt" in out_static

    # Simulated TOCTOU: file resolves inside workspace, then is concurrently swapped
    # with a symlink pointing outside workspace right before open_confined_file runs.
    victim = ws / "victim.txt"
    victim.write_text("ORIGINAL_SAFE", encoding="utf-8")
    real_open_confined = inline_attachments.open_confined_file

    def swap_before_open(path: Path, anchor_root: Path) -> int:
        if path == victim.resolve():
            victim.unlink()
            victim.symlink_to(outside)
        return real_open_confined(path, anchor_root)

    monkeypatch.setattr(
        "agent_gateway.message_handler.message_handler.open_confined_file",
        swap_before_open,
    )
    out_toctou = MessageHandler.resolve_at_file_references(
        "read @victim.txt", cwd=str(ws)
    )
    assert "OUTSIDE_SYMLINK_SECRET" not in out_toctou
    assert "@victim.txt" in out_toctou


def test_open_confined_file_rejects_symlink_segment_directly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    target = ws / "target.txt"
    target.write_text("DATA", encoding="utf-8")

    # Cross-platform check: verify open_confined_file fails with ELOOP if target is a symlink
    if os.name == "nt":
        monkeypatch.setattr(Path, "is_symlink", lambda self: self == target)
        with pytest.raises(OSError) as exc_info:
            inline_attachments.open_confined_file(target, ws)
        assert exc_info.value.errno == errno.ELOOP
    else:
        outside = tmp_path / "outside.txt"
        outside.write_text("SECRET", encoding="utf-8")
        link = ws / "link.txt"
        link.symlink_to(outside)
        with pytest.raises(OSError) as exc_info:
            inline_attachments.open_confined_file(link, ws)
        assert exc_info.value.errno == errno.ELOOP
