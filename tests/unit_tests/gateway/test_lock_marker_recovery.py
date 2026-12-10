# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""A damaged marker is advisory; the operating system lock remains authoritative."""

import pytest

from agent_gateway.gateway_lock import GatewayLock


@pytest.mark.parametrize("marker", [b"\xff", b'{"pid":1e400}'], ids=["invalid-utf8", "overflowing-pid"])
def test_unreadable_marker_does_not_bypass_held_workspace_lock(tmp_path, marker):
    owner = GatewayLock(tmp_path)
    assert owner.acquire(timeout=0)
    contender = GatewayLock(tmp_path)
    try:
        owner.lock_path.write_bytes(marker)
        assert GatewayLock.find_holder(tmp_path) is None
        assert not contender.acquire(timeout=0)
    finally:
        owner.release()

    assert contender.acquire(timeout=0)
    contender.release()
