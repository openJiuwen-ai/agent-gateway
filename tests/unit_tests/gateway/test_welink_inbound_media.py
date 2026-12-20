# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.im_platforms.welink import welink_connect as welink


def test_first_usable_new_file_wins_without_reading_other_candidates(tmp_path, monkeypatch):
    old, bad, first, last = (tmp_path / name for name in ("old", "error", "first", "last"))
    for path in (old, bad, first, last):
        path.write_bytes(b"<html>" if path == bad else b"valid")
    listings = iter([[old], [old, bad, first, last]])
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(next(listings)))
    probe = Mock(wraps=welink._usable_file)
    monkeypatch.setattr(welink, "_usable_file", probe)
    cli = Mock()
    cli.download_share_link.return_value.ok = True
    assert welink._download_share(cli, "share", tmp_path) == first
    assert [call.args[0] for call in probe.call_args_list] == [bad, first]


def test_overwritten_file_is_fallback_only_after_new_files_are_rejected(tmp_path, monkeypatch):
    original = tmp_path / "original"
    original.write_bytes(b"")
    error = tmp_path / "error"

    def download(*args):
        original.write_bytes(b"overwritten")
        error.write_bytes(b'{"code":403}')
        return SimpleNamespace(ok=True)

    probe = Mock(wraps=welink._usable_file)
    monkeypatch.setattr(welink, "_usable_file", probe)
    assert welink._download_share(SimpleNamespace(download_share_link=download), "share", tmp_path) == original
    assert [call.args[0] for call in probe.call_args_list] == [error, original]


@pytest.mark.parametrize("payload, valid", [(b"", False), (b"{error}", False), (b"<html>", False), (b"x" * 32, True)])
def test_validation_reads_only_the_file_header(tmp_path, monkeypatch, payload, valid):
    path = tmp_path / "attachment"
    path.write_bytes(payload)
    stream = BytesIO(payload)
    read = Mock(wraps=stream.read)
    monkeypatch.setattr(stream, "read", read)
    monkeypatch.setattr(Path, "open", lambda *args, **kwargs: stream)
    assert welink._usable_file(path) is valid
    read.assert_called_once_with(8)


@pytest.mark.parametrize("payload", [b"<!-- error -->", b"<!DOCTYPE html>"])
def test_download_rejects_html_error_pages(tmp_path, payload):
    cli = Mock()

    def download(link, output_dir, access_code):
        (output_dir / "attachment").write_bytes(payload)
        return Mock(ok=True)

    cli.download_share_link.side_effect = download
    assert welink._download_share(cli, "share", tmp_path) is None
    assert (tmp_path / "attachment").read_bytes() == payload
