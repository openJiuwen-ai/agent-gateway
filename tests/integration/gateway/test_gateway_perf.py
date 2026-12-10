# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the three forwarding profiles without performance assertions."""

import json
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.integration
@pytest.mark.parametrize(("scenario", "ingress", "southbound"), [
    ("personal", "WS /ws", "fixed-ws"),
    ("enterprise", "POST /api/v1/chat/completions", "runtime-http-sse"),
    ("agentos", "WS /ws", "adx-ws"),
])
def test_perf_quick_real_gateway(scenario, ingress, southbound):
    result = subprocess.run([sys.executable, "scripts/perf.py", "run", "--scenario", scenario],
                            cwd=ROOT, text=True, capture_output=True, timeout=65, check=False)
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["valid"] and report["load"]["quick_overlap"]
    assert report["config"]["ingress"] == ingress
    assert report["config"]["southbound"] == southbound
    assert report["metrics"]["sent"] == report["metrics"]["successes"] == 2
    assert report["metrics"]["latency_ms"]["forward"]["count"] == 2
