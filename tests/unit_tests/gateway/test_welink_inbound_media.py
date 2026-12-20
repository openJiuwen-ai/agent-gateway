# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent_gateway.channel_manager.im_platforms.welink import welink_connect as welink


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
