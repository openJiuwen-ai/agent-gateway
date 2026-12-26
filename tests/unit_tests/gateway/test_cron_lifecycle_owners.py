# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""定时任务生命周期路由登记文件：写入中断与内容损坏时的恢复行为。"""

from __future__ import annotations

import json

import pytest

from agent_gateway.cron.lifecycle_owners import LifecycleOwners


def test_failed_replace_keeps_original_and_allows_retry(tmp_path, monkeypatch) -> None:
    registry = tmp_path / "cron_lifecycle_owners.json"
    registry.write_text(json.dumps({"owners": ["gw-a"]}), encoding="utf-8")
    owners = LifecycleOwners(tmp_path / "cron.json")

    def broken_replace(source, destination):  # noqa: ANN001
        raise OSError("disk full")

    monkeypatch.setattr("agent_gateway.cron.lifecycle_owners.os.replace", broken_replace)
    with pytest.raises(OSError):
        owners.remember("gw-b")
    assert registry.read_text(encoding="utf-8") == json.dumps({"owners": ["gw-a"]})
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []

    monkeypatch.undo()
    reopened = LifecycleOwners(tmp_path / "cron.json")
    reopened.remember("gw-b")
    assert json.loads(registry.read_text(encoding="utf-8")) == {
        "owners": ["", "gw-a", "gw-b"]
    }
    assert reopened.read() == {"gw-a", "gw-b", ""}


@pytest.mark.parametrize(
    ("broken", "expected_error", "error_match"),
    [
        (
            json.dumps({"owners": "gw-a"}),
            ValueError,
            "invalid cron lifecycle routing registry",
        ),
        (
            json.dumps({"owners": ["gw-a", 3]}),
            ValueError,
            "invalid cron lifecycle routing registry",
        ),
        ("{not-json", json.JSONDecodeError, None),
        ("[]", TypeError, None),
    ],
)
def test_remember_refuses_invalid_registry_and_keeps_original(
    tmp_path, broken, expected_error, error_match
) -> None:
    registry = tmp_path / "cron_lifecycle_owners.json"
    registry.write_text(broken, encoding="utf-8")
    owners = LifecycleOwners(tmp_path / "cron.json")

    with pytest.raises(expected_error, match=error_match):
        owners.remember("gw-b")

    assert registry.read_text(encoding="utf-8") == broken
