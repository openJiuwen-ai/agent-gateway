# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Windows process diagnostics must not replace workspace lock ownership."""

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import psutil
import pytest

from agent_gateway import gateway_lock
from agent_gateway.gateway_lock import GatewayLock


@pytest.fixture
def windows_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GatewayLock:
    monkeypatch.delenv("JIUWEN_HARMONY_RUNTIME", raising=False)
    monkeypatch.setattr(gateway_lock, "platform", SimpleNamespace(system=lambda: "Windows"))
    return GatewayLock(tmp_path)


def test_live_holder_is_visible_without_tasklist_only_while_locked(
    windows_lock: GatewayLock, tmp_path: Path,
) -> None:
    assert windows_lock.acquire(timeout=0)
    try:
        marker = windows_lock.lock_path.read_bytes()
        failure = subprocess.CompletedProcess(["tasklist"], 1, "", "ERROR: Invalid query")
        with patch.object(subprocess, "run", return_value=failure):
            holder = GatewayLock.find_holder(tmp_path)
        assert holder is not None
        assert holder["pid"] == os.getpid()
    finally:
        windows_lock.release()

    # A stale marker can still name a live process after the OS lock is gone.
    windows_lock.lock_path.write_bytes(marker)
    assert GatewayLock.find_holder(tmp_path) is None


@pytest.mark.parametrize("result", [False, psutil.AccessDenied(), OSError(), OverflowError()])
def test_held_lock_without_a_confirmed_live_pid_has_no_holder(
    windows_lock: GatewayLock, tmp_path: Path, result: bool | Exception,
) -> None:
    assert windows_lock.acquire(timeout=0)
    try:
        with patch.object(psutil, "pid_exists", side_effect=[result]) as probe:
            assert GatewayLock.find_holder(tmp_path) is None
        probe.assert_called_once_with(os.getpid())
    finally:
        windows_lock.release()
