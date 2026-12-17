# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""``gateway.agentos.max_instances_per_node`` 配置项侧单测。

只覆盖取值与校验；计数与准入属于生命周期侧，不在本文件。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from agent_gateway.extensions.agentos.agentos_router.config import (
    DEFAULT_MAX_INSTANCES_PER_NODE,
    RouterConfig,
    load_router_config,
)
from agent_gateway.southbound.orchestration.managed.agent_manager import AgentManager
from agent_gateway.southbound.orchestration.managed.router import AgentOSRouterClient

ROOT = Path(__file__).resolve().parents[3]
RESOURCES = ROOT / "agent_gateway" / "resources"
FIELD = "gateway.agentos.max_instances_per_node"


def _load(agentos: dict[str, Any] | None = None) -> RouterConfig:
    gateway: dict[str, Any] = {"agent_client": {"type": "agentos_router"}}
    if agentos is not None:
        gateway["agentos"] = agentos
    return load_router_config({"gateway": gateway})


def test_missing_or_blank_key_defaults_to_unlimited() -> None:
    assert DEFAULT_MAX_INSTANCES_PER_NODE == 0
    assert _load().max_instances_per_node == 0
    assert _load({}).max_instances_per_node == 0
    assert _load({"max_instances_per_node": None}).max_instances_per_node == 0
    assert _load({"max_instances_per_node": "  "}).max_instances_per_node == 0


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(1, 1), (8, 8), ("8", 8), (8.0, 8), (" 8 ", 8)],
)
def test_valid_values_are_accepted(raw: Any, expected: int) -> None:
    assert _load({"max_instances_per_node": raw}).max_instances_per_node == expected


@pytest.mark.parametrize("raw", [True, False, 1.5, "abc", -1, "-1", [1]])
def test_invalid_values_are_rejected(raw: Any) -> None:
    with pytest.raises(ValueError, match=FIELD):
        _load({"max_instances_per_node": raw})


def test_client_exposes_the_value_read_only() -> None:
    client = AgentOSRouterClient(
        SimpleNamespace(), SimpleNamespace(), AgentManager(), max_instances_per_node=3
    )
    assert client.max_instances_per_node == 3
    with pytest.raises(AttributeError):
        client.max_instances_per_node = 5  # type: ignore[misc]

    default_client = AgentOSRouterClient(
        SimpleNamespace(), SimpleNamespace(), AgentManager()
    )
    assert default_client.max_instances_per_node == 0


def test_both_gateway_templates_carry_the_key() -> None:
    for name in ("config.yaml", "config.agentos.yaml"):
        data = yaml.safe_load((RESOURCES / name).read_text(encoding="utf-8"))
        assert data["gateway"]["agentos"]["max_instances_per_node"] == 0
