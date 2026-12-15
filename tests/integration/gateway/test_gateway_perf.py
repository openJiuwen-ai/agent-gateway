# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Exercise the three forwarding profiles without performance assertions."""

import json
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import psutil
import pytest


ROOT = Path(__file__).resolve().parents[3]


def kill_tree(pid):
    with suppress(psutil.NoSuchProcess):
        for victim in psutil.Process(pid).children(recursive=True):
            with suppress(psutil.NoSuchProcess):
                victim.kill()


def benchmark(scenario, timeout=65):
    process = subprocess.Popen([sys.executable, "scripts/perf.py", "run", "--scenario", scenario],
                               cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(process.pid)
        process.kill()
        process.communicate()
        raise
    return process.returncode, stdout, stderr


@pytest.mark.integration
@pytest.mark.parametrize(("scenario", "ingress", "southbound"), [
    ("personal", "WS /ws", "fixed-ws"),
    ("enterprise", "POST /api/v1/chat/completions", "runtime-http-sse"),
    ("agentos", "WS /ws", "adx-ws"),
])
def test_perf_quick_real_gateway(scenario, ingress, southbound):
    code, stdout, stderr = benchmark(scenario)
    assert code == 0, stderr or stdout
    report = json.loads(stdout)
    assert report["valid"] and report["load"]["quick_overlap"]
    assert report["config"]["ingress"] == ingress
    assert report["config"]["southbound"] == southbound
    assert report["metrics"]["sent"] == report["metrics"]["successes"] == 2
    assert report["metrics"]["latency_ms"]["forward"]["count"] == 2
