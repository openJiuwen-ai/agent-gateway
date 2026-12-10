# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Lifecycle recovery must keep the routing owners from previous runs."""

import pytest

from agent_gateway.cron import lifecycle_owners
from agent_gateway.cron.lifecycle_owners import LifecycleOwners


def test_failed_owner_publication_keeps_previous_routes_and_retry_adds_new_owner(
    tmp_path, monkeypatch,
):
    cron_path = tmp_path / "jobs.json"
    registry = LifecycleOwners(cron_path)
    registry.remember("existing")
    before = registry.path.read_bytes()

    def fail_replace(source, destination):
        assert destination == registry.path
        raise PermissionError("registry temporarily busy")

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle_owners.os, "replace", fail_replace)
        with pytest.raises(PermissionError, match="temporarily busy"):
            registry.remember("incoming")

    assert registry.path.read_bytes() == before
    assert not list(tmp_path.glob("*.tmp"))
    reopened = LifecycleOwners(cron_path)
    assert reopened.read() == {"", "existing"}
    reopened.remember("incoming")
    assert LifecycleOwners(cron_path).read() == {"", "existing", "incoming"}


def test_invalid_registry_is_preserved_instead_of_replaced_with_partial_routes(tmp_path):
    registry = LifecycleOwners(tmp_path / "jobs.json")
    original = b'{"owners":["existing", null]}'
    registry.path.write_bytes(original)

    with pytest.raises(ValueError, match="invalid cron lifecycle routing registry"):
        registry.remember("incoming")

    assert registry.path.read_bytes() == original
