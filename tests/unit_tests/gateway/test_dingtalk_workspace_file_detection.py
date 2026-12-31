# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_gateway.channel_manager.im_platforms.dingtalk.dingtalk_connect import (
    DingTalkChannel,
    DingTalkConfig,
    _file_path_key,
    _workspace_path_pattern,
)


async def _detect(text: str, workspace_dir: str) -> list[str]:
    return await object.__new__(DingTalkChannel)._detect_workspace_files(text, workspace_dir)


def test_workspace_path_pattern_is_cached_per_directory(tmp_path):
    workspace = str(tmp_path / "workspace")
    other_workspace = str(tmp_path / "other")

    assert _workspace_path_pattern(workspace) is _workspace_path_pattern(workspace)
    assert _workspace_path_pattern(workspace) is not _workspace_path_pattern(
        other_workspace
    )


async def test_workspace_file_detection_accepts_absolute_and_quoted_filename(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report = workspace / "report.pdf"
    report.write_text("report", encoding="utf-8")

    assert await _detect(f'Located {report} and "report.pdf".', str(workspace)) == [
        str(report.resolve())
    ]


@pytest.mark.parametrize(
    "candidate",
    [
        "../../outside.env",
        r"..\..\outside.env",
        "nested/report.pdf",
        r"nested\report.pdf",
    ],
)
async def test_workspace_file_detection_rejects_non_bare_filename_candidates(
    tmp_path, candidate
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "report.pdf").write_text("report", encoding="utf-8")

    assert await _detect(f'"{candidate}"', str(workspace)) == []


async def test_workspace_file_detection_rejects_absolute_path_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.env"
    outside.write_text("secret", encoding="utf-8")

    assert await _detect(f'"{outside}"', str(workspace)) == []


async def test_workspace_file_detection_rejects_same_prefix_sibling_directory(tmp_path):
    workspace = tmp_path / "workspace"
    sibling = tmp_path / "workspace-private"
    workspace.mkdir()
    sibling.mkdir()
    outside = sibling / "report.pdf"
    outside.write_text("secret", encoding="utf-8")

    assert await _detect(f"Located {outside}", str(workspace)) == []


@pytest.mark.skipif(
    os.name == "nt", reason="Windows does not allow colons in filenames"
)
async def test_workspace_file_detection_accepts_colon_in_bare_filename(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report = workspace / "a:report.pdf"
    report.write_text("report", encoding="utf-8")

    assert await _detect('"a:report.pdf"', str(workspace)) == [str(report.resolve())]


async def test_workspace_file_detection_rejects_symlink_outside_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.pdf"
    outside.write_text("secret", encoding="utf-8")
    link = workspace / "report.pdf"
    try:
        link.symlink_to(outside)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Creating symlinks requires Windows privileges")
        raise

    assert await _detect('"report.pdf"', str(workspace)) == []
    assert await _detect(f'"{link}"', str(workspace)) == []


@pytest.mark.asyncio
async def test_fallback_file_deduplication_uses_normalized_path_key(
    tmp_path, monkeypatch
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    report = workspace / "report.pdf"
    report.write_text("report", encoding="utf-8")
    nested = workspace / "nested"
    nested.mkdir()
    alias = nested / ".." / "report.pdf"

    channel = object.__new__(DingTalkChannel)
    channel._running = True
    channel.config = DingTalkConfig(
        send_file_allowed=True, workspace_dir=str(workspace)
    )
    channel._file_service = object()
    channel._sent_file_paths_by_req = {"request-1": {_file_path_key(str(report))}}
    channel._get_access_token = AsyncMock()
    monkeypatch.setattr(channel, "_detect_workspace_files", AsyncMock(return_value=[str(alias)]))

    await channel._send_fallback_files(SimpleNamespace(id="request-1", metadata={}), "report")

    channel._get_access_token.assert_not_awaited()
