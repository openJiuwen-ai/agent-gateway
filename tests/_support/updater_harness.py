# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Shared helpers for updater install-argument tests."""

from __future__ import annotations

from typing import Any

from agent_gateway.common.upgrade_executor import PipExecutor


def noop_status_callback(_: dict[str, Any]) -> None:
    return None


def build_install_args(
    monkeypatch,
    config: dict[str, Any],
    *,
    package: str = "workswarm",
    timeout: int = 20,
    target_version: str = "",
    uv_cmd: str | None = None,
) -> list[str]:
    """Build ``PipExecutor._build_install_args`` output with uv resolution pinned."""
    monkeypatch.setattr(
        PipExecutor, "_resolve_uv_command", staticmethod(lambda: uv_cmd)
    )
    return PipExecutor(config, noop_status_callback)._build_install_args(
        package, timeout, target_version
    )
