# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""The running JiuwenSwarm host version for Core ``requires.host`` checks.

The version comes from the installed ``workswarm`` distribution;
``JIUWENSWARM_HOST_VERSION`` overrides it for tests and deployments without
distribution metadata. Parsing and comparison live in
``openjiuwen.core.extension.versions`` so both hosts share one rule.
"""

from __future__ import annotations

import os
from importlib.metadata import version as distribution_version

HOST_VERSION_ENV = "JIUWENSWARM_HOST_VERSION"


def host_version() -> str | None:
    """Return the running JiuwenSwarm version, or None when it cannot be read."""

    override = os.environ.get(HOST_VERSION_ENV, "").strip()
    if override:
        return override
    for distribution in ("workswarm", "agent-gateway"):
        try:
            return distribution_version(distribution).strip()
        except Exception:  # noqa: BLE001 - a source checkout may not be installed
            continue
    return None
