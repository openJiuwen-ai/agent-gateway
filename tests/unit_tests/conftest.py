# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Opt-in fixtures for unit tests."""

from collections.abc import Iterator

import pytest


@pytest.fixture
def native_web_transport(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Direct Web dispatch has no channel lifecycle to stop a real extension host."""
    from agent_gateway.extensions_v2 import assembly
    from agent_gateway.extensions_v2.config import GatewayExtensionConfig

    monkeypatch.setattr(assembly, "_ASSEMBLY", None)
    monkeypatch.setattr(assembly, "_LOCAL_CLI", None)
    monkeypatch.setattr(assembly, "load_gateway_config", lambda config=None: GatewayExtensionConfig(enabled=False))
    yield
    assert assembly.get_gateway_assembly() is None
    assert assembly._LOCAL_CLI is None
