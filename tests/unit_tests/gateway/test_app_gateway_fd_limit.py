from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
import sys

import pytest


class _StopBeforeServing(Exception):
    pass


def test_main_raises_fd_limit_before_serving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_gateway.app_gateway as app_gateway
    from agent_gateway.common import fd_limits
    from agent_gateway.routing import mcp_remote, session_metadata_remote
    from agent_gateway.startup import lifecycle

    order: list[str] = []

    def stop_before_serving(**kwargs: object) -> None:
        order.append("serve")
        raise _StopBeforeServing

    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["agent-gateway"])
    monkeypatch.setattr(fd_limits, "raise_nofile_soft_limit", lambda: order.append("raise"))
    monkeypatch.setattr(fd_limits, "log_nofile_limit", lambda limit: order.append("log"))
    monkeypatch.setattr(app_gateway, "install_fs_rwlock_task_affinity_patch", lambda: True)
    monkeypatch.setattr(session_metadata_remote, "install", lambda: None)
    monkeypatch.setattr(mcp_remote, "install", lambda: None)
    monkeypatch.setattr(app_gateway, "install_crash_exit_handler", lambda name: None)
    monkeypatch.setattr(app_gateway, "install_async_dump_handler", lambda name: None)
    monkeypatch.setattr(lifecycle, "gateway_workspace_lock", lambda path: nullcontext())
    monkeypatch.setattr(app_gateway, "_run_with_shutdown_signals", stop_before_serving)

    with pytest.raises(_StopBeforeServing):
        app_gateway.main()

    assert order == ["raise", "log", "serve"]
