# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Security unit tests for XiaoYi media download path traversal & SSRF defenses."""

from __future__ import annotations

import asyncio
import importlib.util
import socket
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

try:
    from agent_gateway.channel_manager.im_platforms.xiaoyi.xiaoyi_utils import media
except ModuleNotFoundError:
    _repo_root = Path(__file__).resolve().parents[1]
    _paths_mod = types.ModuleType("agent_gateway.common.paths")
    _paths_mod.get_xy_tmp_dir = lambda: Path(tempfile.gettempdir()) / "xy_tmp_test"
    for pkg in ("agent_gateway", "agent_gateway.common"):
        if pkg not in sys.modules:
            sys.modules[pkg] = types.ModuleType(pkg)
    sys.modules["agent_gateway.common.paths"] = _paths_mod
    _spec = importlib.util.spec_from_file_location(
        "xiaoyi_media_under_test",
        _repo_root
        / "agent_gateway"
        / "channel_manager"
        / "im_platforms"
        / "xiaoyi"
        / "xiaoyi_utils"
        / "media.py",
    )
    assert _spec and _spec.loader
    media = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(media)


@pytest.mark.parametrize(
    "bad_name",
    [
        "../escape.txt",
        "../../etc/cron.d/pwn",
        "/tmp/absolute.txt",
        "subdir/file.png",
        r"subdir\file.png",
        "..",
        ".",
        "",
        "evil\x00.png",
    ],
)
def test_download_and_save_media_rejects_traversal_filenames(tmp_path: Path, bad_name: str) -> None:
    with (
        patch.object(media, "_TMP_MEDIA_PATH", tmp_path),
        patch.object(media, "_fetch_from_url", new=AsyncMock(return_value=(b"abc", "image/png"))) as mock_fetch,
    ):
        with pytest.raises(ValueError):
            asyncio.run(
                media.download_and_save_media(
                    url="https://example.com/a.png",
                    mime_type="image/png",
                    file_name=bad_name,
                )
            )
    mock_fetch.assert_not_awaited()


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1:8080/admin",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.1/status",
        "file:///etc/passwd",
        "ftp://example.com/a.png",
    ],
)
def test_validate_media_url_blocks_ssrf_targets(bad_url: str) -> None:
    with pytest.raises(ValueError):
        media._validate_media_url(bad_url)


def test_download_and_save_media_allows_safe_filename(tmp_path: Path) -> None:
    with (
        patch.object(media, "_TMP_MEDIA_PATH", tmp_path),
        patch.object(media, "_fetch_from_url", new=AsyncMock(return_value=(b"PNGDATA", "image/png"))),
    ):
        result = asyncio.run(
            media.download_and_save_media(
                url="https://example.com/photo.png",
                mime_type="image/png",
                file_name="photo.png",
            )
        )
    assert Path(result.path) == (tmp_path / "photo.png").resolve()
    assert Path(result.path).read_bytes() == b"PNGDATA"
    assert result.file_name == "photo.png"


@pytest.mark.asyncio
async def test_media_connector_rejects_non_public_dns_results(monkeypatch):
    resolver = AsyncMock(return_value=[
        {"hostname": "media.example.com", "host": address, "port": 443,
         "family": socket.AF_INET, "proto": socket.IPPROTO_TCP, "flags": 0}
        for address in ("8.8.8.8", "127.0.0.1")
    ])
    monkeypatch.setattr(media.ThreadedResolver, "resolve", resolver)

    with pytest.raises(ValueError, match="Blocked non-public media URL IP"):
        await media._fetch_from_url("https://media.example.com/photo.png", 1024, 1000)
    resolver.assert_awaited_once()
