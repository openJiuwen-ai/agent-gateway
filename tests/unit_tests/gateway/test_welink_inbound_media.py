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
