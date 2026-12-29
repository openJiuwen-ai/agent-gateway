# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Process-level startup inputs passed through the single-host assembly."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any


def _noop_log_stage(_stage: str) -> None:
    return None


@dataclass
class StartupContext:
    """Process-level startup inputs plus assembly-time bindings for the single host.

    Construction-time fields are supplied by the entrypoint and stay unchanged.
    ``log_stage``, ``startup_t0``, ``preprocessor`` and ``initial_channels_conf``
    are rebound during startup assembly: ``run_single`` fills the logging clock
    and credential-aware preprocessor, and ``assemble_services`` records the
    initial channel configuration. Consumers share this instance, so only the
    owning startup path may update those fields.
    """

    agent_server_url: str
    web_host: str
    web_port: int
    web_path: str
    shutdown_event: asyncio.Event
    config_saved_factory: Callable[..., Any]
    restart_gateway: Callable[[], None]
    process_start_t0: float
    startup_import_phases: list[tuple[str, float]]
    preprocessor: Any
    connect_with_retry: Callable[..., Awaitable[None]]
    web_ws_deflate: bool = False
    required_client_type: str | tuple[str, ...] | None = None
    restart_agentserver: Callable[[str | None], Awaitable[None]] | None = None
    log_stage: Callable[[str], None] = _noop_log_stage
    startup_t0: float = 0.0
    initial_channels_conf: dict[str, Any] = field(default_factory=dict)
