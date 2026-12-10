# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Unreadable Gateway metadata must not interfere with workspace exclusion."""

import json
import os

import pytest

from agent_gateway.gateway_lock import GATEWAY_LOCK_FILENAME, GatewayLock


@pytest.mark.parametrize("marker", [b"\xff", b'{"pid":', b"[]"])
def test_unreadable_marker_during_contention(tmp_path, marker):
    owner = GatewayLock(tmp_path)
    contender = GatewayLock(tmp_path)
    path = tmp_path / GATEWAY_LOCK_FILENAME
    assert owner.acquire(timeout=0)
    try:
        path.write_bytes(marker)
        assert GatewayLock.find_holder(tmp_path) is None
        assert not contender.acquire(timeout=0)
        assert path.read_bytes() == marker
    finally:
        owner.release()

    try:
        assert contender.acquire(timeout=0)
        assert json.loads(path.read_text(encoding="utf-8"))["pid"] == os.getpid()
    finally:
        contender.release()
