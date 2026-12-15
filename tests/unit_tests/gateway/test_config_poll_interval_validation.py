# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.
"""Invalid intervals must not silently stall or accelerate configuration polling."""

import pytest

from agent_gateway.config_poll import scheduler


@pytest.mark.parametrize(("value", "effective"), [(0.5, 1.0), (1e300, 1e300)])
def test_unusual_interval_warns_with_original_value(monkeypatch, caplog, value, effective):
    assert scheduler._poll_interval(value) == effective
    assert str(value) in caplog.text


@pytest.mark.parametrize("value", ["1e999", "-inf", "nan"])
def test_nonfinite_environment_interval_rejected_before_start(monkeypatch, value):
    monkeypatch.setenv("GATEWAY_CONFIG_POLL_INTERVAL_SECONDS", value)
    with pytest.raises(ValueError, match="interval must be finite"):
        scheduler.ConfigPollScheduler(enabled=True)


def test_nonfinite_config_rejected_unless_environment_overrides_it(monkeypatch):
    monkeypatch.delenv("GATEWAY_CONFIG_POLL_INTERVAL_SECONDS", raising=False)
    config = {"gateway": {"config_poll": {"interval_seconds": float("inf")}}}
    monkeypatch.setattr(scheduler, "get_config", lambda: config)
    with pytest.raises(ValueError, match="interval must be finite"):
        scheduler.config_poll_interval_seconds()

    monkeypatch.setenv("GATEWAY_CONFIG_POLL_INTERVAL_SECONDS", "2.5")
    assert scheduler.config_poll_interval_seconds() == 2.5


def test_explicit_scheduler_interval_rejects_nan():
    with pytest.raises(ValueError, match="interval must be finite"):
        scheduler.ConfigPollScheduler(enabled=True, interval_seconds=float("nan"))
